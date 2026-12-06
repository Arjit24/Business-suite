"""Pages for people and passwords: the Users page (Owners), changing your own
password, and the ways back in when it's forgotten (see core.accounts)."""

from django import forms
from django.contrib import messages
from django.contrib.auth import update_session_auth_hash
from django.contrib.auth import views as auth_views
from django.contrib.auth.decorators import login_not_required
from django.contrib.auth.forms import PasswordChangeForm
from django.core.exceptions import ValidationError
from django.db import connection
from django.db.models import Exists, OuterRef
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse_lazy
from django.utils.decorators import method_decorator
from django.views.decorators.http import require_http_methods, require_safe

from core import (
    accounts,
    audit,
    mailer,
    orvel_account,
    orvel_members,
    orvel_website,
    team,
    team_invites,
    team_roles,
    two_factor,
    user_keys,
)
from core.forms import ForgotPasswordForm, RecoverForm, UnlockForm, UserForm
from core.models import AuditEntry, BusinessProfile, TeamInvite, TwoFactor, User
from core.roles import Role, get_role, role_required, with_roles

ROLES = {"owner": Role.OWNER, "manager": Role.MANAGER, "staff": Role.STAFF}
NEW_RECOVERY_KEY = "suite_new_recovery_key"  # session: show a fresh key once


# --- the Users page ---------------------------------------------------------------------


# Team mode: what the Users page says about each person's database login.
LOGIN_STATES = {
    (True, "on"): ("Active", "green"),
    (True, "off"): ("Switched off", "red"),
    (True, None): ("Needs a password reset", "amber"),
    (False, "on"): ("Still on", "red"),
    (False, "off"): ("Switched off", "grey"),
    (False, None): ("None", "grey"),
}


def _login_states(people) -> dict:
    """{user pk: (label, tone)} for each person's database login (team mode)."""
    with connection.cursor() as cursor:
        found = team_roles.login_states(
            cursor, connection.settings_dict["NAME"], [u.pk for u in people]
        )
    return {u.pk: LOGIN_STATES[(u.is_active, found[u.pk])] for u in people}


@role_required(Role.OWNER)
@require_safe
def users(request):
    confirmed = TwoFactor.objects.filter(user=OuterRef("pk"), confirmed_at__isnull=False)
    people = with_roles(
        User.objects.order_by("-is_active", "username").annotate(has_two_factor=Exists(confirmed))
    )
    team_on = team.is_on()
    orvel_on = orvel_members.is_on()
    states = _login_states(people) if team_on else {}
    rows = [
        {
            "user": u,
            "role": get_role(u) if u.is_active else None,
            "two_factor": u.has_two_factor,
            "login": states.get(u.pk),
        }
        for u in people
    ]
    return render(
        request,
        "core/users.html",
        {
            "rows": rows,
            "email_ready": accounts.email_ready(),
            "team_on": team_on,
            "invites": list(team_invites.waiting()) if team_on else [],
            "orvel_on": orvel_on,
            "number_kept": orvel_on and orvel_members.has_kept_number(request.user),
        },
    )


@role_required(Role.OWNER)
@require_http_methods(["POST"])
def team_invite(request):
    """Make a one-time code for another computer to join the team; shown once."""
    try:
        code = team_invites.create(request.user)
    except team.TeamError as error:
        messages.error(request, str(error))
        return redirect("users")
    return render(
        request,
        "core/team_invite.html",
        {"code": code, "hours": int(team_invites.LIFETIME.total_seconds() // 3600)},
    )


@role_required(Role.OWNER)
@require_http_methods(["POST"])
def team_invite_cancel(request, pk):
    team_invites.cancel(get_object_or_404(TeamInvite, pk=pk))
    messages.success(request, "The invite is cancelled: its code no longer works.")
    return redirect("users")


def _shown_once(request, user, password, *, new):
    number = getattr(user, "member_number", "")
    return render(
        request,
        "core/user_password.html",
        {
            "person": user,
            "password": password,
            "new": new,
            "member_number": orvel_members.display(number) if number else "",
        },
    )


@role_required(Role.OWNER)
@require_http_methods(["GET", "POST"])
def user_add(request):
    form = UserForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        data = form.cleaned_data
        try:
            user, password = accounts.add_user(
                username=data["username"],
                role=ROLES[data["role"]],
                first_name=data["first_name"],
                last_name=data["last_name"],
                email=data["email"],
                by=request.user,
            )
        except accounts.AccountError as error:
            general = str(error) == accounts.NEEDS_ADMIN or isinstance(error, accounts.OrvelRefused)
            form.add_error(None if general else "username", str(error))
        else:
            return _shown_once(request, user, password, new=True)
    return render(request, "core/user_form.html", {"form": form, "person": None})


@role_required(Role.OWNER)
@require_http_methods(["GET", "POST"])
def user_edit(request, pk):
    person = get_object_or_404(User, pk=pk)
    action = request.POST.get("action", "save") if request.method == "POST" else ""
    if action == "reset":
        try:
            password = accounts.reset_to_temporary(person, by=request.user)
        except accounts.AccountError as error:
            messages.error(request, str(error))
            return redirect("user_edit", pk=person.pk)
        return _shown_once(request, person, password, new=False)
    if action == "email":
        try:
            accounts.email_reset_link(request, person, by=request.user)
        except (accounts.AccountError, mailer.MailError) as error:
            messages.error(request, str(error))
        else:
            messages.success(request, f"Sent a reset link to {person.email}.")
        return redirect("user_edit", pk=person.pk)
    if action == "switch_off":
        try:
            ended = accounts.switch_off(person, by=request.user)
        except accounts.AccountError as error:
            messages.error(request, str(error))
            return redirect("user_edit", pk=person.pk)
        done = f"{person.get_username()} is switched off and can't sign in."
        if team.is_on():
            done += (
                f" Their database login is disabled; {ended} open connection"
                f"{'' if ended == 1 else 's'} ended."
            )
        messages.success(request, done)
        return redirect("users")
    if action == "member_number":
        try:
            number = accounts.give_member_number(person, by=request.user)
        except accounts.AccountError as error:
            messages.error(request, str(error))
            return redirect("user_edit", pk=person.pk)
        return render(
            request,
            "core/member_number.html",
            {"person": person, "member_number": orvel_members.display(number)},
        )
    if action == "two_factor_off":
        two_factor.turn_off(person)
        messages.success(request, f"Two-step sign-in is off for {person.get_username()}.")
        return redirect("user_edit", pk=person.pk)
    role = get_role(person)
    initial = {
        "username": person.username,
        "first_name": person.first_name,
        "last_name": person.last_name,
        "email": person.email,
        "role": role.name.lower() if role else "staff",
        "is_active": person.is_active,
    }
    form = UserForm(request.POST if action == "save" else None, initial=initial, editing=True)
    if action == "save" and form.is_valid():
        data = form.cleaned_data
        try:
            accounts.update_user(
                person,
                role=ROLES[data["role"]],
                is_active=data["is_active"],
                first_name=data["first_name"],
                last_name=data["last_name"],
                email=data["email"],
                by=request.user,
            )
        except accounts.AccountError as error:
            form.add_error(None, str(error))
        else:
            messages.success(request, f"Saved {person.get_username()}.")
            return redirect("users")
    return render(
        request,
        "core/user_form.html",
        {
            "form": form,
            "person": person,
            "email_ready": accounts.email_ready(),
            "two_factor": two_factor.is_on(person),
            "is_me": person.pk == request.user.pk,
            "team_on": team.is_on(),
            "orvel_on": orvel_members.is_on(),
        },
    )


# --- the business number, kept on this computer -------------------------------------------


class BusinessNumberForm(forms.Form):
    business_number = forms.CharField(
        max_length=40,
        help_text="The number that starts with B, from when the Orvel account was made.",
        widget=forms.TextInput(attrs={"autocomplete": "off", "spellcheck": "false"}),
    )
    password = forms.CharField(
        label="Your password",
        widget=forms.PasswordInput(attrs={"autocomplete": "current-password"}),
        help_text="The business number is kept locked under it.",
    )


@role_required(Role.OWNER)
@require_http_methods(["GET", "POST"])
def business_number(request):
    """Keep the business number on this computer, locked under the Owner's
    password (core.orvel_members): names of people go to Orvel encrypted
    with it, and it stands in for an Owner device."""
    if not orvel_members.is_on():
        raise Http404
    if request.method == "POST" and request.POST.get("action") == "forget":
        orvel_members.forget(request.user)
        messages.success(request, "The business number isn't kept on this computer any more.")
        return redirect("users")
    form = BusinessNumberForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        data = form.cleaned_data
        if not request.user.check_password(data["password"]):
            form.add_error("password", "That password isn't right.")
        else:
            try:
                number = orvel_members.check_number(data["business_number"])
            except orvel_account.AccountError as error:
                form.add_error("business_number", str(error))
            else:
                if not orvel_account.key_is_open(request.user):
                    orvel_account.signed_in(request.user, data["password"])
                orvel_members.keep_number(request.user, number, data["password"])
                messages.success(
                    request, "The business number is kept on this computer, locked for you."
                )
                return redirect("users")
    return render(
        request,
        "core/business_number.html",
        {"form": form, "kept": orvel_members.has_kept_number(request.user)},
    )


class WebsitePasswordForm(forms.Form):
    name = forms.CharField(
        label="Business name",
        max_length=orvel_website.NAME_MAX_CHARACTERS,
        required=False,
        help_text="Shown on the Owner pages. Encrypted here first: Orvel's server can't read it.",
    )
    password1 = forms.CharField(
        label="Website password",
        min_length=orvel_website.MIN_LENGTH,
        widget=forms.PasswordInput(attrs={"autocomplete": "new-password"}),
        help_text=f"At least {orvel_website.MIN_LENGTH} characters, used only for the website.",
    )
    password2 = forms.CharField(
        label="The same password again",
        widget=forms.PasswordInput(attrs={"autocomplete": "new-password"}),
    )

    def clean(self):
        data = super().clean()
        if data.get("password1") and data.get("password1") != data.get("password2"):
            self.add_error("password2", "The two passwords aren't the same.")
        return data


@role_required(Role.OWNER)
@require_http_methods(["GET", "POST"])
def website_password(request):
    """Set the password for Orvel's Owner pages (core.orvel_website), with the business
    number kept on this computer. The password is turned into a check before it's sent."""
    if not orvel_members.is_on():
        raise Http404
    held = bool(orvel_members.held_number(request.user.pk))
    form = WebsitePasswordForm(request.POST or None, initial={"name": BusinessProfile.get().name})
    if request.method == "POST" and held and form.is_valid():
        data = form.cleaned_data
        try:
            business_id = orvel_website.set_password(request.user, data["password1"], data["name"])
        except orvel_account.AccountError as error:
            form.add_error(None, str(error))
        else:
            audit.record(
                AuditEntry.Action.UPDATE,
                object_type="orvel_website",
                object_label="Password for Orvel's Owner pages",
                request=request,
            )
            messages.success(
                request,
                f"Website password saved. Sign in to Orvel's Owner pages with business ID "
                f"{business_id} and this password.",
            )
            return redirect("users")
    return render(
        request,
        "core/website_password.html",
        {"form": form, "held": held, "accounts_url": orvel_account.server_url()},
    )


# --- your own password ------------------------------------------------------------------


@require_http_methods(["GET", "POST"])
def password_change(request):
    form = PasswordChangeForm(request.user, request.POST or None)
    if request.method == "POST" and form.is_valid():
        held = user_keys.current()
        if not user_keys.private_keys(request.user):  # forgotten since a restart: open it again
            held = user_keys.unlock(request, request.user, form.cleaned_data["old_password"])
        try:
            with user_keys.using(held):
                accounts.set_password(
                    request.user, form.cleaned_data["new_password1"], by=request.user
                )
        except (accounts.AccountError, team_roles.RoleError) as error:
            form.add_error(None, str(error))
        else:
            update_session_auth_hash(request, request.user)  # stay signed in here
            messages.success(request, "Your password is changed.")
            return redirect("security")
    return render(
        request,
        "core/password_change.html",
        {"form": form, "temporary": request.user.must_change_password},
    )


# --- forgotten passwords ------------------------------------------------------------------


@login_not_required
@require_http_methods(["GET", "POST"])
def password_forgot(request):
    form = ForgotPasswordForm(request.POST or None)
    sent = False
    if request.method == "POST" and form.is_valid():
        accounts.forgot_password(request, form.cleaned_data["identifier"])
        sent = True  # the same answer whether or not the account exists
    return render(
        request,
        "registration/password_forgot.html",
        {"form": form, "sent": sent, "email_ready": accounts.email_ready()},
    )


@method_decorator(login_not_required, name="dispatch")
class PasswordResetConfirmView(auth_views.PasswordResetConfirmView):
    """The page an emailed link opens: choose a new password."""

    template_name = "registration/password_reset_confirm.html"
    success_url = reverse_lazy("login")

    def dispatch(self, *args, **kwargs):
        if team.is_on():  # no way into the database from here (core.accounts)
            raise Http404
        return super().dispatch(*args, **kwargs)

    def form_valid(self, form):
        response = super().form_valid(form)
        user = form.user
        user.must_change_password = False
        user.save(update_fields=["must_change_password"])
        accounts._log(user, "reset with an emailed link", by=user)
        orvel_members.forget(user)  # its copy of the business number can't be opened now
        # Their old key can't be opened now: retired, kept for what's sealed to it.
        user_keys.password_changed(user, form.cleaned_data["new_password1"])
        user_keys.sync(user)
        messages.success(self.request, "Your password is changed. Sign in with the new one.")
        return response


@login_not_required
@require_http_methods(["GET", "POST"])
def password_recover(request):
    form = RecoverForm(request.POST or None)
    new_key = None
    if request.method == "POST" and form.is_valid():
        data = form.cleaned_data
        try:
            new_key = accounts.recover(
                request, data["username"], data["key"], data["new_password1"]
            )
        except accounts.AccountError as error:
            form.add_error(None, str(error))
        except ValidationError as error:
            form.add_error("new_password1", error)
    return render(request, "registration/password_recover.html", {"form": form, "new_key": new_key})


# --- opening your keys again --------------------------------------------------------------

UNLOCK_TRIES = 5  # per person, per 15 minutes


@require_http_methods(["GET", "POST"])
def unlock(request):
    """Open your key pair again (core.user_keys): after the app restarted, or,
    with an old password, what was locked to it before a reset."""
    from django.core.cache import cache
    from django.utils.http import url_has_allowed_host_and_scheme

    target = request.POST.get("next") or request.GET.get("next") or "/"
    if not url_has_allowed_host_and_scheme(target, {request.get_host()}):
        target = "/"
    form = UnlockForm(request.POST or None)
    tries = f"unlock-tries:{request.user.pk}"
    if request.method == "POST" and form.is_valid():
        password = form.cleaned_data["password"]
        if cache.get(tries, 0) >= UNLOCK_TRIES:
            form.add_error(None, "Too many tries. Wait 15 minutes and try again.")
        elif request.user.check_password(password):
            user_keys.unlock(request, request.user, password)
            messages.success(request, "Unlocked.")
            return redirect(target)
        elif user_keys.unlock(request, request.user, password, old=True):
            messages.success(request, "Unlocked what was locked to your old password.")
            return redirect(target)
        else:
            cache.add(tries, 0, 15 * 60)
            cache.incr(tries)
            form.add_error("password", "That isn't your password, or an old one.")
    return render(
        request,
        "core/unlock.html",
        {
            "form": form,
            "next": target,
            "open": bool(user_keys.private_keys(request.user)),
            "old_keys": user_keys.locked_to_old_keys(request.user),
        },
    )
