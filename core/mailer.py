"""Sending email through the business's own mail server (SMTP).

The settings, including the password, live in SUITE_EMAIL_CONFIG in the data
folder (readable only by this user), never in backups; in team mode they are
the team's, in the database, and only Owners' logins can read the password
(core.shared_settings). Every email sent is in the audit log. Tests
(SUITE_EMAIL_USE_DJANGO_BACKEND) use Django's configured backend instead,
which keeps messages in memory.

In team mode an email asked for on a computer whose login can't read the
password (Staff emailing an invoice, a Manager's computer running the daily
reminders) waits in the database (core.models.OutgoingEmail) until a
computer where an Owner is signed in sends it (`send_waiting`, from the
desktop app's background loop). `send` returns False when it did that.
"""

import base64
from email.utils import formataddr, parseaddr
from pathlib import Path

from django.conf import settings
from django.core.mail import EmailMessage, get_connection
from django.core.validators import validate_email

from core import audit, shared_settings
from core.models import AuditEntry, OutgoingEmail

KIND = "email"
MAX_TRIES = 5

SECURITY = {"starttls": "STARTTLS (port 587)", "ssl": "SSL/TLS (port 465)", "none": "None"}


class MailError(ValueError):
    """Email can't be sent; the message is safe to show."""


def config_path() -> Path:
    """The settings file of a single-computer install."""
    return shared_settings.file_path(KIND)


def load() -> dict:
    return shared_settings.load(KIND)


def save(config: dict) -> None:
    shared_settings.save(KIND, config)


def sends_here() -> bool:
    """Can this computer send email itself right now? Not in team mode when
    the login running this can't read the mail password: then emails wait for
    an Owner's computer."""
    return shared_settings.can_read_secrets()


def is_set_up() -> bool:
    config = load()
    return bool(config.get("host") and config.get("from_email"))


def sender(config=None) -> str:
    config = config if config is not None else load()
    return formataddr((config.get("from_name", ""), config.get("from_email", "")))


def _connection(config):
    if getattr(settings, "SUITE_EMAIL_USE_DJANGO_BACKEND", False):
        return get_connection()
    security = config.get("security", "starttls")
    return get_connection(
        backend="django.core.mail.backends.smtp.EmailBackend",
        host=config["host"],
        port=int(config.get("port") or (465 if security == "ssl" else 587)),
        username=config.get("username") or None,
        password=config.get("password") or None,
        use_tls=security == "starttls",
        use_ssl=security == "ssl",
        timeout=30,
    )


def clean_addresses(text: str) -> list[str]:
    """'a@x.com, Bee <b@y.com>' → ['a@x.com', 'b@y.com']; refuses bad ones."""
    found = []
    for part in (text or "").replace(";", ",").split(","):
        address = parseaddr(part.strip())[1]
        if not address:
            continue
        try:
            validate_email(address)
        except Exception as error:  # noqa: BLE001 (Django's ValidationError)
            raise MailError(f"{part.strip()} isn't an email address.") from error
        found.append(address)
    return found


def send(*, to, subject, body, attachments=(), about=None, user=None, config=None) -> bool:
    """Send one email. `to` is a list of addresses; `attachments` are
    (file name, bytes, mime type). `about` is the record it concerns, for the
    audit log. Returns True when sent, False when it waits for an Owner's
    computer (team mode)."""
    config = config if config is not None else load()
    if not (config.get("host") and config.get("from_email")):
        raise MailError("Set up email first, in Settings → Email.")
    if not to:
        raise MailError("Who should it go to? Add an email address.")
    if not sends_here():
        _wait(to=to, subject=subject, body=body, attachments=attachments, about=about, user=user)
        return False
    _deliver(config, to=to, subject=subject, body=body, attachments=attachments)
    _record_sent(to, subject, about=about, user=user)
    return True


def _deliver(config, *, to, subject, body, attachments) -> None:
    message = EmailMessage(
        subject=subject.replace("\n", " ")[:200],
        body=body,
        from_email=sender(config),
        to=list(to),
        reply_to=[config["reply_to"]] if config.get("reply_to") else None,
        connection=_connection(config),
    )
    for name, content, mime in attachments:
        message.attach(name, content, mime)
    try:
        message.send()
    except (OSError, Exception) as error:  # noqa: BLE001 (smtplib raises many kinds)
        raise MailError(f"The mail server didn't accept it: {error}") from error


def _record_sent(to, subject, *, about=None, user=None, **extra) -> None:
    changes = {"emailed_to": ", ".join(to), "subject": subject[:200], **extra}
    if about is not None:
        audit.record(AuditEntry.Action.UPDATE, about, changes=changes, user=user)
    else:
        audit.record(
            AuditEntry.Action.UPDATE,
            object_type="email",
            object_label=subject[:200],
            changes=changes,
            user=user,
        )


# --- waiting for an Owner's computer (team mode) ------------------------------------------


def _asker(user):
    """(user id, label) of whoever asks: the person whose login runs this
    (the database checks it's them)."""
    from core import team_login
    from core.models import User

    login = team_login.current()
    user_id = login.user_id if login and login.user_id else getattr(user, "pk", None)
    if user is None or str(getattr(user, "pk", "")) != str(user_id):
        user = User.objects.filter(pk=user_id).only("username").first() if user_id else None
    return user_id, (user.get_username() if user is not None else "")


def _wait(*, to, subject, body, attachments, about, user) -> OutgoingEmail:
    asked_by_id, asked_by_label = _asker(user)
    waiting = OutgoingEmail.objects.create(
        to=list(to),
        subject=subject.replace("\n", " ")[:200],
        body=body,
        attachments=[
            [name, base64.b64encode(content).decode("ascii"), mime]
            for name, content, mime in attachments
        ],
        about_type=about._meta.label_lower if about is not None else "",
        about_id=str(about.pk) if about is not None else "",
        about_label=str(about)[:200] if about is not None else "",
        asked_by_id=asked_by_id,
        asked_by_label=asked_by_label,
    )
    changes = {"email_waiting": ", ".join(to), "subject": subject[:200]}
    if about is not None:
        audit.record(AuditEntry.Action.UPDATE, about, changes=changes, user=user)
    else:
        audit.record(
            AuditEntry.Action.UPDATE,
            object_type="email",
            object_label=subject[:200],
            changes=changes,
            user=user,
        )
    return waiting


def waiting():
    """Emails waiting to be sent (Owners only, in team mode)."""
    return OutgoingEmail.objects.all()


def send_waiting(*, limit: int = 50) -> list[str]:
    """Send what waits (an Owner's computer, team mode), once per business
    at a time. An email that fails is tried again on later rounds, up to
    MAX_TRIES times; then it stays for an Owner to try again or discard
    (Settings → Email). Returns what was done."""
    from core import dblock

    if not (shared_settings.in_database() and sends_here()):
        return []
    done = []
    with dblock.held("outgoing_email") as got:
        if not got:
            return []
        config = load()
        if not (config.get("host") and config.get("from_email")):
            return []
        for item in OutgoingEmail.objects.filter(tries__lt=MAX_TRIES)[:limit]:
            attachments = [
                (name, base64.b64decode(data), mime) for name, data, mime in item.attachments
            ]
            try:
                _deliver(
                    config,
                    to=item.to,
                    subject=item.subject,
                    body=item.body,
                    attachments=attachments,
                )
            except MailError as error:
                OutgoingEmail.objects.filter(pk=item.pk).update(
                    tries=item.tries + 1, error=str(error)[:1000]
                )
                done.append(f"Couldn't send '{item.subject}': {error}")
                continue
            audit.record(
                AuditEntry.Action.UPDATE,
                object_type=item.about_type or "email",
                object_id=item.about_id,
                object_label=item.about_label or item.subject,
                changes={
                    "emailed_to": ", ".join(item.to),
                    "subject": item.subject,
                    "asked_by": item.asked_by_label,
                },
            )
            item.delete()
            done.append(f"Sent '{item.subject}' to {', '.join(item.to)}")
    return done


def try_again(pk) -> None:
    OutgoingEmail.objects.filter(pk=pk).update(tries=0, error="")


def discard(pk, *, user=None) -> None:
    item = OutgoingEmail.objects.filter(pk=pk).first()
    if item is None:
        return
    item.delete()
    audit.record(
        AuditEntry.Action.DELETE,
        object_type="email",
        object_label=item.subject,
        changes={"discarded_email_to": ", ".join(item.to)},
        user=user,
    )


def send_test(to: str, *, user=None, config=None) -> bool:
    return send(
        to=clean_addresses(to),
        subject="Test email from Orvel",
        body="This is a test. If you can read it, Orvel can send email.\n",
        user=user,
        config=config,
    )
