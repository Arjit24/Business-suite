"""Team mode sign-in: every person connects to the database as themself.

Each Orvel user has their own Postgres login (core.team_roles). Its password
is never stored anywhere: it is derived from the person's Orvel password with
Argon2id and a per-person salt kept in the database (`orvel_gate.login`).

Signing in:

1. The install's gate login (the only one in team.json) calls
   `orvel_gate.login_info(username)`, which returns the person's login name,
   salt and Argon2id settings, or nothing.
2. The password is derived and a connection is opened as the person's login.
   If the database refuses it, the password is wrong (core.team_auth turns
   that into a failed sign-in, which django-axes counts).
3. The normal Django check runs, as that login (password hash, two-step code).

The derived password then lives in this process's memory (`Login`), found
through a random token in the person's session, which in team mode is a file
on this computer (never in the shared database). Restarting the app forgets
every `Login`, so everyone signs in again. `TeamLoginMiddleware` puts the
request's `Login` in a context variable; the team database backend
(core.db_backends.team) reads it to choose the credentials for each request.
Requests nobody is signed in to use the gate login, which can read no tables.

Without team mode none of this runs.
"""

import base64
import contextlib
import contextvars
import secrets
import threading
import time
from dataclasses import dataclass, field

from django.conf import settings

SESSION_KEY = "_team_login"  # the session's token for its Login (never the secret)
TWO_FACTOR_PENDING = "two_factor_pending"  # core.two_factor.SESSION_KEY
HASH_LEN = 32

# Argon2id settings for new salts. Each person's row keeps the settings their
# secret was made with, so these can be raised later without breaking sign-in.
DEFAULT_KDF = {"time_cost": 3, "memory_cost": 64 * 1024, "parallelism": 1}

# Used for names nobody has, so a wrong username takes as long as a wrong password.
_DUMMY_SALT = "orvel-no-such-person"

_current: contextvars.ContextVar = contextvars.ContextVar("orvel_team_login", default=None)
_override: contextvars.ContextVar = contextvars.ContextVar("orvel_team_override", default=None)


# --- deriving passwords ----------------------------------------------------------


def kdf_params() -> dict:
    return dict(getattr(settings, "SUITE_TEAM_KDF", None) or DEFAULT_KDF)


def new_salt() -> str:
    return base64.urlsafe_b64encode(secrets.token_bytes(16)).decode().rstrip("=")


def derive_bytes(password: str, salt: str, *, time_cost, memory_cost, parallelism) -> bytes:
    from argon2.low_level import Type, hash_secret_raw

    return hash_secret_raw(
        password.encode("utf-8"),
        salt.encode("ascii"),
        time_cost=int(time_cost),
        memory_cost=int(memory_cost),
        parallelism=int(parallelism),
        hash_len=HASH_LEN,
        type=Type.ID,
    )


def derive(password: str, salt: str, **params) -> str:
    """The Postgres password for this Orvel password and salt (43 characters,
    256 random-looking bits: well above Neon's 60-bit minimum)."""
    raw = derive_bytes(password, salt, **params)
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


# --- who is signed in, in memory only ----------------------------------------------


@dataclass(eq=False)
class Login:
    """One signed-in person on this install. Never pickled, logged or saved."""

    role_name: str
    secret: str = field(repr=False)
    user_id: str = ""
    rank: int = 0  # core.roles rank at sign-in, for choosing who runs background work
    admin: object = field(default=None, repr=False)  # core.team.Target, Owners only
    used: float = field(default_factory=time.monotonic)

    @property
    def credentials(self) -> tuple[str, str]:
        return self.role_name, self.secret


_held: dict[str, Login] = {}
_held_lock = threading.Lock()


def _idle_limit() -> float:
    return float(getattr(settings, "SESSION_COOKIE_AGE", 2 * 60 * 60))


def hold(login: Login) -> str:
    """Keep `login` in memory; returns the token the session keeps."""
    token = secrets.token_urlsafe(32)
    with _held_lock:
        _expire()
        _held[token] = login
    return token


def _expire() -> None:
    now = time.monotonic()
    for token in [t for t, found in _held.items() if now - found.used > _idle_limit()]:
        del _held[token]


def find(token: str | None) -> Login | None:
    if not token:
        return None
    with _held_lock:
        found = _held.get(token)
        if found is None:
            return None
        if time.monotonic() - found.used > _idle_limit():
            del _held[token]
            return None
        found.used = time.monotonic()
        return found


def forget(token: str | None) -> None:
    with _held_lock:
        _held.pop(token or "", None)


def forget_user(user_id) -> None:
    """Sign someone out everywhere on this install (switched off, password reset)."""
    with _held_lock:
        for token in [t for t, found in _held.items() if found.user_id == str(user_id)]:
            del _held[token]


def forget_all() -> None:
    with _held_lock:
        _held.clear()


def signed_in(min_rank: int = 0) -> list[Login]:
    """The people signed in on this install, highest role first."""
    with _held_lock:
        _expire()
        found = [login for login in _held.values() if login.rank >= min_rank]
    return sorted(found, key=lambda login: -login.rank)


# --- credentials for the database backend -------------------------------------------


def current() -> Login | None:
    """The Login of the request being handled, if anyone is signed in to it."""
    return _current.get()


def credentials() -> tuple[str, str] | None:
    """(user, password) for the database right now, or None for the gate login."""
    override = _override.get()
    if override is not None:
        return override
    login = _current.get()
    return login.credentials if login is not None else None


def activate(login: Login | None):
    """Use `login` for the rest of this context (a request). Returns a reset token."""
    return _current.set(login)


def deactivate(token) -> None:
    _current.reset(token)


@contextlib.contextmanager
def acting_as(user: str, password: str):
    """Run database work as another login (the Owner's admin connection, or a
    signed-in person for background work). Not inside a transaction: the
    connection is replaced, which a transaction can't survive."""
    token = _override.set((user, password))
    try:
        yield
    finally:
        _override.reset(token)


@contextlib.contextmanager
def as_login(login: Login):
    with acting_as(*login.credentials):
        token = _current.set(login)
        try:
            yield
        finally:
            _current.reset(token)


# --- the gate ----------------------------------------------------------------------


def _connect_as(user: str, password: str):
    """A plain psycopg connection to the team database as `user`."""
    import psycopg

    db = settings.DATABASES["default"]
    return psycopg.connect(
        host=db["HOST"],
        port=db.get("PORT") or 5432,
        dbname=db["NAME"],
        user=user,
        password=password,
        autocommit=True,
        **(db.get("OPTIONS") or {}),
    )


def gate_credentials() -> tuple[str, str]:
    config = getattr(settings, "SUITE_TEAM", None) or {}
    if config.get("gate_role"):
        return config["gate_role"], config.get("gate_password") or ""
    db = settings.DATABASES["default"]
    return db.get("USER") or "", db.get("PASSWORD") or ""


@dataclass(frozen=True)
class GateInfo:
    role_name: str
    salt: str
    time_cost: int
    memory_cost: int
    parallelism: int

    @property
    def params(self) -> dict:
        return {
            "time_cost": self.time_cost,
            "memory_cost": self.memory_cost,
            "parallelism": self.parallelism,
        }


def login_info(username: str) -> GateInfo | None:
    """Ask the gate for this person's login name and salt."""
    with _connect_as(*gate_credentials()) as conn:
        row = conn.execute(
            "SELECT role_name, salt, time_cost, memory_cost, parallelism "
            "FROM orvel_gate.login_info(%s)",
            [username.strip()],
        ).fetchone()
    return GateInfo(*row) if row else None


def refused(error) -> bool:
    """Did the database refuse the login (wrong password, or switched off)?"""
    if getattr(error, "sqlstate", None) in ("28P01", "28000"):
        return True
    text = str(error).lower()
    return "password authentication failed" in text or "not permitted to log in" in text


def open_login(username: str, password: str) -> Login | None:
    """Derive the person's database password and check the database takes it.
    None if the username is unknown or the database refuses the password.
    Other database errors (unreachable) are raised."""
    import psycopg

    info = login_info(username)
    if info is None:
        derive(password, _DUMMY_SALT, **kdf_params())
        return None
    secret = derive(password, info.salt, **info.params)
    try:
        _connect_as(info.role_name, secret).close()
    except psycopg.OperationalError as error:
        if refused(error):
            return None
        raise
    return Login(role_name=info.role_name, secret=secret)


# --- the middleware ----------------------------------------------------------------


class TeamLoginMiddleware:
    """In team mode, use the signed-in person's database login for this request.

    Goes after SessionMiddleware and before AuthenticationMiddleware (which
    reads the user from the database as that person). A session whose Login
    isn't in memory (the app restarted, or it was forgotten) is signed out.
    """

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        from core import team

        if not team.is_on():
            return self.get_response(request)
        session = request.session
        token = session.get(SESSION_KEY)
        login = find(token)
        auth_user = session.get("_auth_user_id")
        if login is not None and auth_user and str(auth_user) != login.user_id:
            login = None
        if login is not None and not auth_user and not session.get(TWO_FACTOR_PENDING):
            login = None  # gave up half way through signing in
        if login is None and (token or auth_user):
            forget(token)
            session.flush()
        reset = activate(login)
        try:
            return self.get_response(request)
        finally:
            deactivate(reset)


def on_logout(sender, request=None, **kwargs) -> None:
    if request is not None and hasattr(request, "session"):
        forget(request.session.get(SESSION_KEY))
