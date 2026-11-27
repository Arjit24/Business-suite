"""Sending email through the business's own mail server (SMTP).

The settings, including the password, live in SUITE_EMAIL_CONFIG in the data
folder (readable only by this user), never in the database or backups. Every
email sent is in the audit log. Tests (SUITE_EMAIL_USE_DJANGO_BACKEND) use
Django's configured backend instead, which keeps messages in memory.
"""

import json
import os
from email.utils import formataddr, parseaddr
from pathlib import Path

from django.conf import settings
from django.core.mail import EmailMessage, get_connection
from django.core.validators import validate_email

from core import audit
from core.models import AuditEntry

SECURITY = {"starttls": "STARTTLS (port 587)", "ssl": "SSL/TLS (port 465)", "none": "None"}


class MailError(ValueError):
    """Email can't be sent; the message is safe to show."""


def config_path() -> Path:
    return Path(settings.SUITE_EMAIL_CONFIG)


def load() -> dict:
    try:
        return json.loads(config_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def save(config: dict) -> None:
    path = config_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(".tmp")
    fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        json.dump(config, handle, indent=2)
    os.replace(temporary, path)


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


def send(*, to, subject, body, attachments=(), about=None, user=None, config=None) -> None:
    """Send one email. `to` is a list of addresses; `attachments` are
    (file name, bytes, mime type). `about` is the record it concerns, for the
    audit log."""
    config = config if config is not None else load()
    if not (config.get("host") and config.get("from_email")):
        raise MailError("Set up email first, in Settings → Email.")
    if not to:
        raise MailError("Who should it go to? Add an email address.")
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
    changes = {"emailed_to": ", ".join(to), "subject": subject[:200]}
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


def send_test(to: str, *, user=None, config=None) -> None:
    send(
        to=clean_addresses(to),
        subject="Test email from Business Suite",
        body="This is a test. If you can read it, Business Suite can send email.\n",
        user=user,
        config=config,
    )
