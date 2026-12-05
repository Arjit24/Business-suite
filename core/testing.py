"""Test helpers for team mode's database grants (Phase 7 step 7).

`as_database_login(user)` runs the code inside as `user`'s own Postgres
login would, without passwords: it gives the test database the team groups
and grants (core.db_grants), makes a login role for the user with the groups
their role gives, and `SET ROLE`s to it. Privileges and row-level security
then apply exactly as they would to that person in team mode, while the
test's transaction (and its data) stays the same.

The root conftest.py wraps every test-client request by a signed-in user in
it on Postgres, so the whole test suite checks that the app's own flows work
under the grants. Set SUITE_TEST_AS_LOGINS=0 to switch that off.

Postgres only. The role statements go through the raw connection, so they
don't count in `assertNumQueries`.
"""

import contextlib

from django.db import connection

from core import db_grants, team_roles

_SALT = "test-no-password"


def _raw(statement, params=None):
    connection.ensure_connection()
    return connection.connection.execute(statement, params)


def _exists(role: str) -> bool:
    return _raw("SELECT 1 FROM pg_roles WHERE rolname = %s", [role]).fetchone() is not None


def dbname() -> str:
    return connection.settings_dict["NAME"]


def ensure_team_groups() -> None:
    """The member group and everything core.db_grants makes, in the test
    database (inside the current transaction, unless none is open)."""
    member = team_roles.member_role(dbname())
    if not _exists(member):
        _raw(f"CREATE ROLE {db_grants.q(member)} NOLOGIN")
        _raw(f"GRANT USAGE ON SCHEMA orvel_gate TO {db_grants.q(member)}")
        db_grants.apply(_Raw(), dbname())


class _Raw:
    def execute(self, statement, params=None):
        return _raw(statement, params)


def login_role(user) -> str:
    """A NOLOGIN role standing in for `user`'s login, with their groups."""
    ensure_team_groups()
    name = dbname()
    role = team_roles.person_role(name, user.pk)
    if not _exists(role):
        _raw(
            f"CREATE ROLE {db_grants.q(role)} NOLOGIN IN ROLE "
            f"{db_grants.q(team_roles.member_role(name))}"
        )
    _raw(
        "INSERT INTO orvel_gate.login "
        "(username, role_name, salt, time_cost, memory_cost, parallelism, user_id) "
        "VALUES (%s, %s, %s, 1, 1, 1, %s) ON CONFLICT (username) DO UPDATE "
        "SET role_name = EXCLUDED.role_name, user_id = EXCLUDED.user_id",
        [user.get_username().lower(), role, _SALT, str(user.pk)],
    )
    db_grants.sync_login(_Raw(), name, role, user.pk)
    return role


@contextlib.contextmanager
def as_database_login(user):
    role = login_role(user)
    _raw(f"SET ROLE {db_grants.q(role)}")
    connection.person_override = True
    try:
        yield role
    finally:
        connection.person_override = None
        with contextlib.suppress(Exception):  # an aborted transaction resets it anyway
            _raw("RESET ROLE")


class _SessionRequest:
    def __init__(self, session):
        self.session = session


def unlock_keys(client, user, password: str):
    """Open `user`'s key pair (core.user_keys) for the client's session, as
    signing in through the form does; force_login doesn't. Sign the client
    in first. Returns the Held keys."""
    from core import user_keys

    session = client.session
    held = user_keys.unlock(_SessionRequest(session), user, password)
    session.save()
    return held


# --- Orvel accounts (core.orvel_account) ------------------------------------------


class FakeAccountsServer:
    """The accounts server's API (accounts_server/README.md), in memory.

    `with FakeAccountsServer().installed(tmp_path) as server:` points the app
    at it (SUITE_ACCOUNTS_URL, a keys folder holding its public key, a fresh
    device folder) and answers the app's calls without a network. Tests
    make businesses and members, revoke them, change roles, rotate the key,
    or set `down = True` to be unreachable. Time comes from
    core.orvel_account._now, so `frozen(...)` moves both.
    """

    URL = "https://accounts.test"

    def __init__(self):
        from core import account_tokens

        self.private, public = account_tokens.new_device_key()
        self.kid = account_tokens.paserk_id(public)
        self.keys = [
            {
                "kid": self.kid,
                "public_key": account_tokens.paserk_public(public),
                "endorsed_by": None,
                "endorsement": None,
            }
        ]
        self.members: dict[str, dict] = {}  # number → {id, business, role, status}
        self.devices: dict[str, dict] = {}  # id → {member, public_key, status}
        self.nonces: set[str] = set()
        self.down = False
        self.calls: list[tuple[str, str]] = []

    # --- test controls

    def add_business(self) -> str:
        import secrets

        return "b_" + secrets.token_hex(8)

    def add_member(self, business: str, role: str = "owner") -> str:
        import secrets

        alphabet = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"
        number = "M" + "".join(secrets.choice(alphabet) for _ in range(19))
        self.members[number] = {
            "id": "m_" + secrets.token_hex(8),
            "business": business,
            "role": role,
            "status": "active",
        }
        return number

    def member(self, number: str) -> dict:
        from core import orvel_account

        return self.members[orvel_account.normalize_number(number)]

    def revoke(self, number: str) -> None:
        self.member(number)["status"] = "revoked"

    def set_role(self, number: str, role: str) -> None:
        self.member(number)["role"] = role

    def rotate(self) -> str:
        """A new signing key, endorsed by the current one; tokens use it from now on."""
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

        from core import account_tokens

        private, public = account_tokens.new_device_key()
        kid, text = account_tokens.paserk_id(public), account_tokens.paserk_public(public)
        signature = Ed25519PrivateKey.from_private_bytes(self.private).sign(
            account_tokens.key_message(text)
        )
        self.keys.append(
            {
                "kid": kid,
                "public_key": text,
                "endorsed_by": self.kid,
                "endorsement": account_tokens.b64e(signature),
            }
        )
        self.kid, self.private = kid, private
        return kid

    def token_for(self, device_id: str) -> str:
        from datetime import timedelta

        from core import account_tokens, orvel_account

        device = self.devices[device_id]
        member = next(m for m in self.members.values() if m["id"] == device["member"])
        now = orvel_account._now().replace(microsecond=0)

        claims = {
            "business_id": member["business"],
            "member_id": member["id"],
            "device_id": device_id,
            "role": member["role"],
            "status": member["status"],
            "iat": now.isoformat(),
            "sync_by": (now + timedelta(days=2)).isoformat(),
            "read_only_after": (now + timedelta(days=14)).isoformat(),
            "kid": self.kid,
        }
        return account_tokens.sign(self.private, claims, self.kid)

    # --- the API

    def __call__(self, method: str, url: str, body: dict | None):
        import secrets

        from cryptography.exceptions import InvalidSignature
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

        from core import account_tokens

        path = url.removeprefix(self.URL)
        self.calls.append((method, path))
        if self.down:
            raise OSError("Network is unreachable")
        body = body or {}
        if (method, path) == ("GET", "/v1/keys"):
            return 200, {"current": self.kid, "keys": self.keys}
        if (method, path) == ("POST", "/v1/devices"):
            member = self.members.get(body.get("member_number", ""))
            if member is None:
                return 401, {"error": "unknown_number", "detail": "Unknown number."}
            if member["status"] != "active":
                return 403, {"error": "revoked", "detail": "Revoked."}
            device_id = "d_" + secrets.token_hex(8)
            self.devices[device_id] = {
                "member": member["id"],
                "public_key": body["public_key"],
                "status": "active",
            }
            return 201, {
                "device_id": device_id,
                "member_id": member["id"],
                "business_id": member["business"],
                "role": member["role"],
                "token": self.token_for(device_id),
            }
        if (method, path) == ("GET", "/v1/challenge"):
            nonce = secrets.token_urlsafe(24)
            self.nonces.add(nonce)
            return 200, {"nonce": nonce}
        if (method, path) == ("POST", "/v1/tokens"):
            nonce, device_id = body.get("nonce", ""), body.get("device_id", "")
            if nonce not in self.nonces:
                return 401, {"error": "bad_challenge", "detail": "Bad challenge."}
            self.nonces.discard(nonce)
            device = self.devices.get(device_id)
            if device is None:
                return 404, {"error": "not_found", "detail": "Not found."}
            try:
                Ed25519PublicKey.from_public_bytes(
                    account_tokens.b64d(device["public_key"])
                ).verify(
                    account_tokens.b64d(body.get("signature", "")),
                    account_tokens.challenge_message(device_id, nonce),
                )
            except (InvalidSignature, ValueError):
                return 401, {"error": "bad_signature", "detail": "Bad signature."}
            member = next(m for m in self.members.values() if m["id"] == device["member"])
            if device["status"] != "active" or member["status"] != "active":
                return 403, {"error": "revoked", "detail": "Revoked."}
            return 200, {"token": self.token_for(device_id)}
        return 404, {"error": "not_found", "detail": "Not found."}

    @contextlib.contextmanager
    def installed(self, folder):
        """Point the app at this server, with its first key as the shipped one."""
        from pathlib import Path

        from django.test import override_settings

        from core import orvel_account

        folder = Path(folder)
        keys = folder / "account-keys"
        keys.mkdir(parents=True, exist_ok=True)
        first = self.keys[0]
        (keys / "test.pub").write_text(first["public_key"] + "\n", encoding="utf-8")
        original = orvel_account._transport
        orvel_account._transport = self
        orvel_account.forget_all()
        try:
            with override_settings(
                SUITE_ACCOUNTS_URL=self.URL,
                SUITE_ACCOUNTS_KEYS=str(keys),
                SUITE_ACCOUNTS_DIR=str(folder / "orvel-account"),
            ):
                yield self
        finally:
            orvel_account._transport = original
            orvel_account.forget_all()


@contextlib.contextmanager
def frozen(moment):
    """core.orvel_account (and the fake server) see `moment` as now. Pass a
    datetime, or a list holding one to move it during the block."""
    from core import orvel_account

    original = orvel_account._now
    orvel_account._now = (lambda: moment[0]) if isinstance(moment, list) else (lambda: moment)
    try:
        yield
    finally:
        orvel_account._now = original
