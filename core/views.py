import contextlib
import datetime
import io
import tempfile

from django.conf import settings
from django.contrib import messages
from django.contrib.auth import login, logout
from django.contrib.auth import views as auth_views
from django.contrib.auth.decorators import login_not_required
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.paginator import Paginator
from django.db import IntegrityError, transaction
from django.http import FileResponse, Http404, HttpResponse
from django.shortcuts import redirect, render
from django.utils import timezone
from django.utils.http import url_has_allowed_host_and_scheme
from django.utils.safestring import mark_safe
from django.views.decorators.http import require_http_methods, require_safe

from core import (
    accounts,
    audit,
    backup,
    cloud_backup,
    daily,
    logo,
    mailer,
    modules,
    orvel_account,
    setup,
    team,
    team_auth,
    team_invites,
    team_login,
    two_factor,
    user_keys,
)
from core.account_views import NEW_RECOVERY_KEY
from core.forms import AuditFilterForm, BusinessProfileForm, LogoForm, SetupForm
from core.models import AuditEntry, BusinessProfile, User
from core.modules import ModuleError, enable, enabled_manifests, get_manifest, quick_actions_for
from core.roles import Role, assign_role, has_role, role_required


def home(request):
    """Start page: a greeting and the "New" menu. The modules' numbers and
    widgets come from dashboard_panels() once the page shows: they take a few
    dozen queries, which is slow over a network database."""
    enabled = enabled_manifests()
    return render(
        request,
        "core/home.html",
        {
            "stats": [m for m in enabled if m.dashboard_stats],
            "quick_actions": quick_actions_for(request.user),
            "hour": timezone.localtime().hour,
            "today": timezone.localdate(),
        },
    )


@require_safe
def dashboard_panels(request):
    """The dashboard's stat tiles and widgets, loaded by the start page."""
    enabled = enabled_manifests()
    return render(
        request,
        "core/_dashboard_panels.html",
        {
            "widgets": [m for m in enabled if m.dashboard_widget],
            "stats": [m for m in enabled if m.dashboard_stats],
            "today": timezone.localdate(),
        },
    )


class LoginView(auth_views.LoginView):
    template_name = "registration/login.html"
    redirect_authenticated_user = True

    def form_valid(self, form):
        """Right password: sign in, or ask for the code first if the person
        has two-step sign-in on."""
        user = form.get_user()
        login = getattr(self.request, "team_login", None)
        if login is not None:  # team mode: this person's own database login
            problem = team_auth.check_database(login)
            if problem:
                form.add_error(None, problem)
                return self.form_invalid(form)
            self.request.session[team_login.SESSION_KEY] = team_login.hold(login)
        # Their own key pair (People's HR data), held for this session; usable
        # once signed in, after the two-step code if they have one.
        user_keys.unlock(self.request, user, form.cleaned_data["password"])
        # Their Orvel device key on this computer (core.orvel_account): opened
        # and held for the background sync, or made for their member number.
        orvel_account.signed_in(user, form.cleaned_data["password"])
        if not two_factor.is_on(user):
            return super().form_valid(form)
        two_factor.remember_pending(self.request, user, user.backend, self.get_success_url())
        return redirect("two_factor")


@login_not_required
@require_http_methods(["GET", "POST"])
def two_factor_step(request):
    """The second step of signing in: the code from the app, or a backup code."""
    waiting = two_factor.pending(request)
    if waiting is None:
        messages.info(request, "Sign in again: that took too long.")
        return redirect("login")
    user = User.objects.filter(pk=waiting["user"], is_active=True).first()
    if user is None:
        return redirect("login")
    error = ""
    if request.method == "POST":
        if two_factor.verify(user, request.POST.get("code", "")):
            request.session.pop(two_factor.SESSION_KEY, None)
            login(request, user, backend=waiting["backend"])
            target = waiting.get("next") or "/"
            if not url_has_allowed_host_and_scheme(target, {request.get_host()}):
                target = "/"
            return redirect(target)
        if two_factor.failed(request, user) >= 5:
            request.session.pop(two_factor.SESSION_KEY, None)
            messages.error(request, "Too many wrong codes. Sign in again.")
            return redirect("login")
        error = "That code isn't right, or was used already. Try the newest one."
    return render(request, "registration/two_factor.html", {"error": error})


@require_http_methods(["GET", "POST"])
def security(request):
    """Each person turns their own two-step sign-in on or off; Owners can
    require it for everyone."""
    user = request.user
    action = request.POST.get("action") if request.method == "POST" else ""
    backup_codes = None
    error = ""
    if action == "start":
        two_factor.start_setup(user)
    elif action == "confirm":
        backup_codes = two_factor.confirm_setup(user, request.POST.get("code", ""))
        if backup_codes is None:
            error = "That code isn't right. Type the 6 digits the app shows now."
        else:
            messages.success(request, "Two-step sign-in is on.")
    elif action == "codes" and two_factor.is_on(user):
        if two_factor.verify(user, request.POST.get("code", "")):
            backup_codes = two_factor.new_backup_codes(user)
            messages.success(request, "New backup codes made. The old ones no longer work.")
        else:
            error = "That code isn't right."
    elif action == "off" and two_factor.is_on(user):
        if two_factor.required() and not has_role(user, Role.OWNER):
            error = "The Owner requires two-step sign-in, so it can't be turned off."
        elif two_factor.verify(user, request.POST.get("code", "")):
            two_factor.turn_off(user)
            messages.success(request, "Two-step sign-in is off.")
            return redirect("security")
        else:
            error = "That code isn't right."
    elif action == "recovery_key" and has_role(user, Role.OWNER):
        request.session[NEW_RECOVERY_KEY] = accounts.new_recovery_key(user)
        return redirect("security")
    elif action in ("require", "allow") and has_role(user, Role.OWNER):
        if action == "require" and not two_factor.is_on(user):
            error = "Turn it on for yourself first, so you aren't locked out."
        else:
            profile = BusinessProfile.get()
            profile.require_two_factor = action == "require"
            profile.save()
            messages.success(
                request,
                "Everyone now needs two-step sign-in."
                if profile.require_two_factor
                else "Two-step sign-in is now up to each person.",
            )
            return redirect("security")
    found = two_factor.status(user)
    context = {
        "found": found,
        "backup_codes": backup_codes,
        "error": error,
        "left": two_factor.backup_codes_left(user) if found and found.is_on else 0,
        "required": two_factor.required(),
        "asked": request.GET.get("required") == "1",
        "is_owner": has_role(user, Role.OWNER),
        "recovery_key": request.session.pop(NEW_RECOVERY_KEY, None),
        "has_recovery_key": accounts.has_recovery_key(user),
        "recovery_opens_keys": user_keys.has_recovery_lock(user),
        "email_ready": accounts.email_ready(),
    }
    if found and not found.is_on:
        issuer = BusinessProfile.get().name or "Orvel"
        uri = two_factor.setup_uri(found, issuer)
        context["qr"] = mark_safe(two_factor.qr_svg(uri))  # noqa: S308 (made by segno)
        context["secret_groups"] = " ".join(
            found.secret[i : i + 4] for i in range(0, len(found.secret), 4)
        )
    return render(request, "core/security.html", context)


@role_required(Role.MANAGER)
@require_http_methods(["GET", "POST"])
def business_profile(request):
    """Owners edit the business name, address, currency, timezone and locale.
    Owners and Managers change the business's logo (core.logo)."""
    is_owner = has_role(request.user, Role.OWNER)
    profile = BusinessProfile.get()
    action = request.POST.get("action", "profile") if request.method == "POST" else ""
    form = (
        BusinessProfileForm(request.POST if action == "profile" else None, instance=profile)
        if is_owner
        else None
    )
    logo_form = LogoForm(
        request.POST if action == "logo" else None, request.FILES if action == "logo" else None
    )
    if action == "profile":
        if not is_owner:
            raise PermissionDenied
        if form.is_valid():
            form.save()
            messages.success(request, "Business profile saved.")
            return redirect("business_profile")
    elif action == "logo" and logo_form.is_valid():
        try:
            logo.save(logo_form.cleaned_data["logo"])
        except ValidationError as error:
            logo_form.add_error("logo", error)
        else:
            messages.success(request, "Logo saved. It shows for everyone in the business.")
            return redirect("business_profile")
    elif action == "remove_logo":
        if logo.remove():
            messages.success(request, "Logo removed. The Orvel mark shows in its place.")
        return redirect("business_profile")
    return render(
        request,
        "core/business_profile.html",
        {"form": form, "logo_form": logo_form, "profile": profile},
    )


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
    can_join = team.is_available() and not team.restart_needed()
    if request.method == "POST" and request.POST.get("action") == "join" and can_join:
        try:
            business = team_invites.use(request.POST.get("invite", ""), settings.SUITE_TEAM_DIR)
        except team.TeamError as error:
            messages.error(request, str(error))
            return redirect("setup")
        return render(request, "core/team_joined.html", {"business": business})
    with_account = not setup.owner_exists()
    profile = BusinessProfile.objects.first()
    initial = {"timezone": "UTC"}
    if profile:
        initial.update(
            business_name=profile.name, currency=profile.currency, timezone=profile.timezone
        )
    with_orvel = with_account and orvel_account.is_on()
    form = SetupForm(
        request.POST or None, initial=initial, with_account=with_account, with_orvel=with_orvel
    )
    enrolment = None
    if request.method == "POST" and form.is_valid() and with_orvel:
        # The Owner's member number: enrol this computer before saving anything.
        try:
            enrolment = orvel_account.register(form.cleaned_data["member_number"])
        except orvel_account.AccountError as problem:
            form.add_error("member_number", str(problem))
        else:
            if enrolment.token.role != "owner":
                form.add_error(
                    "member_number",
                    "That is not an Owner's member number. Use the one Orvel showed "
                    "with your business number.",
                )
    if request.method == "POST" and form.is_valid():
        bid = enrolment.token.business_id if enrolment else ""
        done, owner = _complete_setup(form.cleaned_data, with_account, bid)
        if not done:
            raise Http404  # someone else finished setup a moment ago
        setup.forget()
        if enrolment is not None:
            orvel_account.save_enrolment(owner, enrolment, form.cleaned_data["password1"])
        if with_account:
            login(request, owner, backend="django.contrib.auth.backends.ModelBackend")
            held = user_keys.unlock(request, owner, form.cleaned_data["password1"])
            # Their way back in without email: shown once, on the Security page.
            with user_keys.using(held):
                request.session[NEW_RECOVERY_KEY] = accounts.new_recovery_key(owner)
            messages.success(
                request,
                f"Welcome, {owner}. {form.cleaned_data['business_name']} is ready. "
                "First, save your recovery key.",
            )
            return redirect("security")
        messages.success(request, "Setup is complete. Sign in to continue.")
        return redirect("login")
    return render(
        request,
        "core/setup.html",
        {
            "form": form,
            "with_account": with_account,
            "data_dir": getattr(settings, "DATA_DIR", None),
            "can_join": can_join,
            "with_orvel": with_orvel,
            "new_account_url": orvel_account.new_account_url(),
        },
    )


@transaction.atomic
def _complete_setup(data, with_account, orvel_business_id=""):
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
    if orvel_business_id:
        profile.orvel_business_id = orvel_business_id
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


# --- backup -----------------------------------------------------------------


def _backup_name(prefix="orvel-backup"):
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
            name = _backup_name("orvel-export")
            response["Content-Disposition"] = f'attachment; filename="{name}.zip"'
            return response
        if action == "restore":
            return _restore(request)
        if action.startswith("cloud_"):
            return _cloud(request, action)
        return redirect("backup")
    cloud = cloud_backup.load()
    last_at = None
    if cloud.get("last", {}).get("at"):
        with contextlib.suppress(ValueError):
            last_at = datetime.datetime.fromisoformat(cloud["last"]["at"])
    remote, remote_error = [], ""
    if cloud_backup.is_set_up() and request.GET.get("list") == "1":
        try:
            remote = cloud_backup.remote_backups()
        except cloud_backup.CloudBackupError as error:
            remote_error = str(error)
    return render(
        request,
        "core/backup.html",
        {
            "backups": backup.list_backups(),
            "folder": backup.backup_dir(),
            "keep": settings.SUITE_BACKUP_KEEP,
            "cloud": cloud,
            "cloud_on": cloud_backup.is_set_up(),
            "cloud_where": cloud_backup.describe(cloud),
            "cloud_last_at": last_at,
            "remote": remote,
            "remote_error": remote_error,
            "listed": request.GET.get("list") == "1",
            "min_passphrase": cloud_backup.MIN_PASSPHRASE,
            "team": team.is_on(),
        },
    )


def _cloud(request, action):
    """Set up, send, switch off or restore from the encrypted cloud backup."""
    post = request.POST
    try:
        if action == "cloud_setup":
            kind = post.get("kind")
            options = (
                {"folder": post.get("folder", "").strip()}
                if kind == "folder"
                else {
                    key: post.get(key, "")
                    for key in ("endpoint", "region", "bucket", "prefix", "access_key")
                }
                | {"secret_key": post.get("secret_key") or None}
            )
            if post.get("passphrase") != post.get("passphrase2"):
                raise cloud_backup.CloudBackupError("The two passphrases aren't the same.")
            cloud_backup.set_up(
                kind=kind,
                passphrase=post.get("passphrase", ""),
                keep=post.get("keep") or cloud_backup.DEFAULT_KEEP,
                user=request.user,
                **options,
            )
            messages.success(request, "Cloud backup is set up. Keep the passphrase safe.")
        elif action == "cloud_send":
            name = cloud_backup.send(user=request.user)
            messages.success(request, f"Encrypted backup {name} sent.")
        elif action == "cloud_off":
            cloud_backup.turn_off(user=request.user)
            messages.success(request, "Cloud backup is off. The copies already sent are kept.")
        elif action == "cloud_restore":
            if post.get("confirm") != "yes":
                raise cloud_backup.CloudBackupError(
                    "Tick the box to confirm that everything will be replaced."
                )
            plain = cloud_backup.fetch(post.get("name", ""), post.get("passphrase", ""))
            return _restore_from(request, plain)
    except backup.BackupError as error:
        if action == "cloud_send":
            cloud_backup.note_failure(error)
        messages.error(request, str(error))
    except (OSError, ValueError) as error:
        messages.error(request, f"That didn't work: {error}")
    return redirect("backup")


def _restore(request):
    upload = request.FILES.get("file")
    if upload is None:
        messages.error(request, "Choose a backup file to restore.")
        return redirect("backup")
    if request.POST.get("confirm") != "yes":
        messages.error(request, "Tick the box to confirm that everything will be replaced.")
        return redirect("backup")
    if upload.read(len(cloud_backup.MAGIC)) == cloud_backup.MAGIC:
        upload.seek(0)
        plain = io.BytesIO()
        try:
            cloud_backup.decrypt_with_passphrase(upload, plain, request.POST.get("passphrase", ""))
        except backup.BackupError as error:
            messages.error(request, str(error))
            return redirect("backup")
        plain.seek(0)
        return _restore_from(request, plain)
    upload.seek(0)
    return _restore_from(request, upload)


def _restore_from(request, fileobj):
    # In team mode, replacing every table needs the database's admin login.
    login = team_login.current() if team.is_on() else None
    if team.is_on() and (login is None or login.admin is None):
        messages.error(request, accounts.NEEDS_ADMIN)
        return redirect("backup")
    try:
        with (
            team_login.acting_as(login.admin.user, login.admin.password)
            if login
            else contextlib.nullcontext()
        ):
            safety = backup.restore(fileobj, user=request.user)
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


@role_required(Role.OWNER)
@require_http_methods(["GET", "POST"])
def email_settings(request):
    """Owners set the mail server, test it, and choose the reminders."""
    config = mailer.load()
    if request.method == "POST":
        post = request.POST
        action = post.get("action")
        if action == "save":
            new = {
                "host": post.get("host", "").strip(),
                "port": post.get("port", "").strip(),
                "security": post.get("security")
                if post.get("security") in mailer.SECURITY
                else "starttls",
                "username": post.get("username", "").strip(),
                "password": post.get("password") or config.get("password", ""),
                "from_email": post.get("from_email", "").strip(),
                "from_name": post.get("from_name", "").strip(),
                "reply_to": post.get("reply_to", "").strip(),
                "overdue_days": max(0, min(90, int(post.get("overdue_days") or 0))),
                "followups": post.get("followups") == "on",
            }
            try:
                for field in ("from_email", "reply_to"):
                    if new[field]:
                        mailer.clean_addresses(new[field])
                if not new["host"] or not new["from_email"]:
                    raise mailer.MailError("Fill in the mail server and the address to send from.")
            except mailer.MailError as error:
                messages.error(request, str(error))
            else:
                mailer.save(new)
                audit.record(
                    AuditEntry.Action.UPDATE,
                    object_type="email_settings",
                    object_label=f"Email settings ({new['host']})",
                    changes={k: v for k, v in new.items() if k != "password"},
                )
                messages.success(request, "Email settings saved.")
        elif action == "test":
            try:
                mailer.send_test(post.get("to", ""), user=request.user)
            except mailer.MailError as error:
                messages.error(request, str(error))
            else:
                messages.success(request, f"Test email sent to {post.get('to')}.")
        elif action in ("send_waiting", "try_again", "discard"):
            if action == "try_again":
                mailer.try_again(post.get("id"))
            elif action == "discard":
                mailer.discard(post.get("id"), user=request.user)
                messages.success(request, "Email discarded.")
            if action != "discard":
                done = mailer.send_waiting()
                messages.info(request, "; ".join(done) or "Nothing was sent.")
        return redirect("email_settings")
    return render(
        request,
        "core/email_settings.html",
        {
            "config": config,
            "security": mailer.SECURITY,
            "set_up": mailer.is_set_up(),
            "last_daily": daily.last_run(),
            "team": team.is_on(),
            "waiting": list(mailer.waiting()) if team.is_on() else [],
            "max_tries": mailer.MAX_TRIES,
        },
    )
