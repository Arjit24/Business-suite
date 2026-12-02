"""Team mode: invite another computer to the team (Phase 7 step 9).

An Owner makes an invite on the Users page. The code holds what a new
install needs to find the team's database and sign people in: the host,
port and database name, and the gate login (which can only look up how a
person signs in, and use an invite). It also holds a random secret; the
database keeps only its sha256, with an expiry 24 hours later.

The new install pastes the code ("Join a team" on the first-start page or
the Team mode page). It connects as the gate login and calls
`orvel_gate.use_invite` (migration core/0011), which checks the secret,
refuses a used or expired invite, marks it used (once: the row is locked),
writes the audit entry and returns the business name. Only then is
`team.json` written; after a restart people sign in with their own login.

What single use does and doesn't protect: the code carries the gate
login's password, as every install's team.json does, so a used or expired
code still names a login that can look up sign-in salts. That login reads
no tables and proves nobody's password; see "Step 9 as built" in
docs/PHASE7_TEAM_MODE.md for why it isn't changed when an invite is used or
a person is removed.

Format: "ORVEL1-" + base64url(4-byte sha256 check + compact JSON). The
check catches a code that was cut short or mistyped before anything is
sent anywhere.
"""

import base64
import binascii
import hashlib
import json
import platform
import secrets
from dataclasses import dataclass, field
from datetime import timedelta

from core import team

PREFIX = "ORVEL1-"
LIFETIME = timedelta(hours=24)
CHECK_BYTES = 4

MISTYPED = (
    "That isn't a whole invite code. Copy it again from the Owner's message: it starts "
    "with ORVEL1- and is one long line."
)
UNKNOWN = "That invite code isn't known to your team's database. Ask the Owner for a new one."
USED = "That invite code was used already: each one works once. Ask the Owner for a new one."
EXPIRED = "That invite code has expired (they last 24 hours). Ask the Owner for a new one."
OUT_OF_DATE = (
    "Your team's database refused this invite's login. Ask the Owner for a new invite code."
)
TOO_OLD = (
    "Your team's database is on an older Orvel that can't take invites yet. Ask the Owner "
    "to sign in once on their computer, then make a new invite code."
)
MESSAGES = {"unknown": UNKNOWN, "used": USED, "expired": EXPIRED}


@dataclass(frozen=True)
class Invite:
    """What an invite code holds. Secrets are never shown or logged."""

    host: str
    port: int
    name: str
    gate_role: str
    gate_password: str = field(repr=False)
    secret: str = field(repr=False)
    options: dict = field(default_factory=dict, compare=False)

    @property
    def target(self) -> team.Target:
        """The team database, reached as the gate login."""
        return team.Target(
            self.host, self.port, self.name, self.gate_role, self.gate_password, self.options
        )


def code_hash(secret: str) -> str:
    return hashlib.sha256(secret.encode("ascii")).hexdigest()


def encode(invite: Invite) -> str:
    payload = {
        "h": invite.host,
        "p": invite.port,
        "d": invite.name,
        "g": invite.gate_role,
        "w": invite.gate_password,
        "s": invite.secret,
    }
    if invite.options:
        payload["o"] = invite.options
    raw = json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8")
    check = hashlib.sha256(raw).digest()[:CHECK_BYTES]
    return PREFIX + base64.urlsafe_b64encode(check + raw).decode("ascii").rstrip("=")


def decode(text: str) -> Invite:
    """Read a pasted code. team.TeamError(MISTYPED) if it isn't a whole one."""
    text = "".join((text or "").split())  # mail programs may wrap long lines
    if text[: len(PREFIX)].upper() != PREFIX:
        raise team.TeamError(MISTYPED)
    body = text[len(PREFIX) :]
    try:
        blob = base64.urlsafe_b64decode(body + "=" * (-len(body) % 4))
    except (binascii.Error, ValueError):
        raise team.TeamError(MISTYPED) from None
    check, raw = blob[:CHECK_BYTES], blob[CHECK_BYTES:]
    if not raw or hashlib.sha256(raw).digest()[:CHECK_BYTES] != check:
        raise team.TeamError(MISTYPED)
    try:
        data = json.loads(raw)
        invite = Invite(
            host=str(data["h"]),
            port=int(data["p"]),
            name=str(data["d"]),
            gate_role=str(data["g"]),
            gate_password=str(data["w"]),
            secret=str(data["s"]),
            options={k: str(v) for k, v in (data.get("o") or {}).items()},
        )
    except (ValueError, KeyError, TypeError, AttributeError):
        raise team.TeamError(MISTYPED) from None
    if not all((invite.host, invite.name, invite.gate_role, invite.secret)):
        raise team.TeamError(MISTYPED)
    return invite


# --- the Owner's side (on a team install, as the Owner's own login) ----------------------


def create(by) -> str:
    """Make an invite; returns the code, to be shown once. Audited (TeamInvite)."""
    from django.conf import settings
    from django.utils import timezone

    from core.models import TeamInvite

    config = getattr(settings, "SUITE_TEAM", None)
    if not config or not config.get("gate_role") or not config.get("gate_password"):
        raise team.TeamError("Invites are for team mode. Set up team mode first.")
    secret = secrets.token_urlsafe(32)
    TeamInvite.objects.create(
        code_hash=code_hash(secret),
        expires_at=timezone.now() + LIFETIME,
        created_by_id=getattr(by, "pk", None),
        created_by_label=by.get_username() if by is not None else "",
    )
    return encode(
        Invite(
            host=config["host"],
            port=int(config.get("port") or team.DEFAULT_PORT),
            name=config["name"],
            gate_role=config["gate_role"],
            gate_password=config["gate_password"],
            secret=secret,
            options={k: v for k, v in (config.get("options") or {}).items()},
        )
    )


def waiting():
    """Invites not used yet and not expired, newest first."""
    from django.utils import timezone

    from core.models import TeamInvite

    return TeamInvite.objects.filter(used_at=None, expires_at__gt=timezone.now())


def cancel(invite) -> None:
    """Make an unused invite expire now (audited)."""
    from django.utils import timezone

    if invite.used_at is None:
        invite.expires_at = timezone.now()
        invite.save(update_fields=["expires_at", "updated_at"])


# --- the new computer's side --------------------------------------------------------------


def computer_name() -> str:
    return (platform.node() or "")[:100]


def use(text: str, data_dir) -> str:
    """Use a pasted invite code: once, in the team's database, then write
    team.json. Returns the business name. team.TeamError says why not."""
    import psycopg

    invite = decode(text)
    target = invite.target
    try:
        conn = team._connect(target)
    except team.TeamError as error:
        if "refused the user name or password" in str(error):
            raise team.TeamError(OUT_OF_DATE) from None
        raise
    with conn:
        try:
            row = conn.execute(
                "SELECT status, business FROM orvel_gate.use_invite(%s, %s)",
                [code_hash(invite.secret), computer_name()],
            ).fetchone()
        except (psycopg.errors.UndefinedFunction, psycopg.errors.InvalidSchemaName):
            raise team.TeamError(TOO_OLD) from None
        except psycopg.errors.InsufficientPrivilege:
            raise team.TeamError(OUT_OF_DATE) from None
        except psycopg.Error as error:
            raise team.TeamError(team._friendly(error, target)) from None
    status, business = row
    if status != "ok":
        raise team.TeamError(MESSAGES.get(status, UNKNOWN))
    team.save_config(
        data_dir,
        target,
        gate_role=invite.gate_role,
        gate_password=invite.gate_password,
        business=business or "",
    )
    return business or ""
