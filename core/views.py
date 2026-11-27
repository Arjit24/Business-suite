import tempfile

from django.conf import settings
from django.contrib import messages
from django.contrib.auth import login, logout
from django.contrib.auth import views as auth_views
from django.contrib.auth.decorators import login_not_required
from django.core.paginator import Paginator
from django.db import IntegrityError, transaction
from django.http import FileResponse, Http404, HttpResponse
from django.shortcuts import redirect, render
from django.utils import timezone
from django.views.decorators.http import require_http_methods, require_safe
from django.views.static import serve

from core import audit, backup, modules, setup
from core.forms import AuditFilterForm, BusinessProfileForm, SetupForm
from core.models import AuditEntry, BusinessProfile, User
from core.modules import ModuleError, enable, enabled_manifests, get_manifest, quick_actions_for
from core.roles import Role, assign_role, role_required


def home(request):
    """Start page: the modules this user can open, plus their dashboard widgets."""
    enabled = enabled_manifests()
    return render(
        request,
        "core/home.html",
        {
            "widgets": [m for m in enabled if m.dashboard_widget],
            "stats": [m for m in enabled if m.dashboard_stats],
            "quick_actions": quick_actions_for(request.user),
            "hour": timezone.localtime().hour,
        },
    )


class LoginView(auth_views.LoginView):
    template_name = "registration/login.html"
    redirect_authenticated_user = True


@role_required(Role.OWNER)
def business_profile(request):
    """Owners edit the business name, address, currency, timezone and locale."""
    profile = BusinessProfile.get()
    form = BusinessProfileForm(request.POST or None, instance=profile)
    if request.method == "POST" and form.is_valid():
        form.save()
        messages.success(request, "Business profile saved.")
        return redirect("business_profile")
    return render(request, "core/business_profile.html", {"form": form})


def module_placeholder(request, key):
    """Stand-in start page for a module that has no real pages yet."""
    return render(request, "core/module_placeholder.html", {"module": get_manifest(key)})


# Switched on by the wizard: nearly every module builds on shared contacts.
SETUP_MODULES = ("contacts",)


@login_not_required
@require_http_methods(["GET", "POST"])
def setup_wizard(request):
    """First run: name the business and create the Owner. 404 once done."""
    if setup.is_complete():
        raise Http404
    with_account = not setup.owner_exists()
    profile = BusinessProfile.objects.first()
    initial = {"timezone": "UTC"}
    if profile:
        initial.update(
            business_name=profile.name, currency=profile.currency, timezone=profile.timezone
        )
    form = SetupForm(request.POST or None, initial=initial, with_account=with_account)
    if request.method == "POST" and form.is_valid():
        done, owner = _complete_setup(form.cleaned_data, with_account)
        if not done:
            raise Http404  # someone else finished setup a moment ago
        setup.forget()
        if with_account:
            login(request, owner, backend="django.contrib.auth.backends.ModelBackend")
            messages.success(
                request, f"Welcome, {owner}. {form.cleaned_data['business_name']} is ready."
            )
            return redirect("home")
        messages.success(request, "Setup is complete. Sign in to continue.")
        return redirect("login")
    return render(
        request,
        "core/setup.html",
        {
            "form": form,
            "with_account": with_account,
            "data_dir": getattr(settings, "DATA_DIR", None),
        },
    )


@transaction.atomic
def _complete_setup(data, with_account):
    """Save the profile (and Owner). Returns (done, owner); done is False if
    another request completed setup first."""
    # Lock the profile row so two wizards can't both finish. With no row yet,
    # the single-row constraint stops a second insert instead.
    profile = BusinessProfile.objects.select_for_update().first() or BusinessProfile()
    if with_account and setup.owner_exists():
        return False, None
    profile.name = data["business_name"]
    profile.currency = data["currency"]
    profile.timezone = data["timezone"]
    profile.full_clean(validate_unique=False)
    try:
        with transaction.atomic():
            profile.save()  # one audited create (or update) with the real values
    except IntegrityError:
        return False, None
    owner = None
    if with_account:
        owner = User.objects.create_user(
            data["username"],
            email=data.get("email", ""),
            password=data["password1"],
            first_name=data.get("first_name", ""),
        )
        assign_role(owner, Role.OWNER)
    for key in SETUP_MODULES:
        enable(key)
    return True, owner


@role_required(Role.OWNER)
@require_http_methods(["GET", "POST"])
def module_settings(request):
    """Owners switch modules on and off. Dependency problems show as errors."""
    if request.method == "POST":
        key, action = request.POST.get("key", ""), request.POST.get("action")
        try:
            name = get_manifest(key).name
            if action == "enable":
                modules.enable(key)
                messages.success(request, f"{name} is on.")
            elif action == "disable":
                modules.disable(key)
                messages.success(request, f"{name} is off.")
        except ModuleError as error:
            messages.error(request, str(error))
        return redirect("module_settings")
    on = modules.enabled_keys()
    rows = [
        {
            "manifest": m,
            "enabled": m.key in on,
            "depends_on": [get_manifest(d).name for d in m.depends_on],
            "needed_by": [d.name for d in modules.manifests() if m.key in d.depends_on],
        }
        for m in modules.manifests()
    ]
    sections = [("module", "Modules", "")]
    if any(m.kind == "plugin" for m in modules.manifests()):
        sections.append(
            (
                "plugin",
                "Plugins",
                "Add-ons for a country or a trade, such as local tax rules. "
                "They change how the modules work, so switch on only the ones you need.",
            )
        )
    return render(request, "core/module_settings.html", {"rows": rows, "sections": sections})


AUDIT_PAGE_SIZE = 50


@role_required(Role.MANAGER)
@require_safe
def audit_log(request):
    """Read-only list of audit entries with filters. Owners and Managers."""
    form = AuditFilterForm(request.GET or None)
    entries = form.filter(AuditEntry.objects.all())
    page = Paginator(entries, AUDIT_PAGE_SIZE).get_page(request.GET.get("page"))
    query = request.GET.copy()
    query.pop("page", None)
    return render(
        request,
        "core/audit_log.html",
        {"form": form, "page": page, "query": query.urlencode()},
    )


@require_safe
def media(request, path):
    """Uploaded files (product images), for signed-in users only."""
    response = serve(request, path, document_root=settings.MEDIA_ROOT)
    response["Cache-Control"] = "private, max-age=3600"
    return response


# --- backup -----------------------------------------------------------------


def _backup_name(prefix="business-suite-backup"):
    return f"{prefix}-{timezone.localtime():%Y%m%d-%H%M}"


@role_required(Role.OWNER)
@require_http_methods(["GET", "POST"])
def backup_page(request):
    """Owners download a backup, restore one, or export everything as CSV."""
    if request.method == "POST":
        action = request.POST.get("action")
        if action == "backup":
            handle = tempfile.TemporaryFile()  # noqa: SIM115 (the response closes it)
            manifest = backup.write_backup(handle, business_name=BusinessProfile.get().name)
            handle.seek(0)
            audit.record(
                AuditEntry.Action.BACKUP,
                object_type="backup",
                object_label=f"Downloaded backup {manifest['created']}",
            )
            return FileResponse(handle, as_attachment=True, filename=f"{_backup_name()}.zip")
        if action == "export":
            data = backup.export_bytes()
            audit.record(
                AuditEntry.Action.EXPORT,
                object_type="export",
                object_label="Exported everything as CSV",
            )
            response = HttpResponse(data, content_type="application/zip")
            name = _backup_name("business-suite-export")
            response["Content-Disposition"] = f'attachment; filename="{name}.zip"'
            return response
        if action == "restore":
            return _restore(request)
        return redirect("backup")
    return render(
        request,
        "core/backup.html",
        {
            "backups": backup.list_backups(),
            "folder": backup.backup_dir(),
            "keep": settings.SUITE_BACKUP_KEEP,
        },
    )


def _restore(request):
    upload = request.FILES.get("file")
    if upload is None:
        messages.error(request, "Choose a backup file to restore.")
        return redirect("backup")
    if request.POST.get("confirm") != "yes":
        messages.error(request, "Tick the box to confirm that everything will be replaced.")
        return redirect("backup")
    try:
        safety = backup.restore(upload, user=request.user)
    except backup.BackupError as error:
        messages.error(request, str(error))
        return redirect("backup")
    # Sign-ins came back with the old data; start a fresh session.
    logout(request)
    messages.success(
        request,
        f"Backup restored. Your data from before is saved as {safety.name}. Sign in again.",
    )
    return redirect("login")


@role_required(Role.OWNER)
@require_safe
def backup_file(request, name):
    path = backup.find_backup(name)
    if path is None:
        raise Http404
    return FileResponse(open(path, "rb"), as_attachment=True, filename=path.name)  # noqa: SIM115
