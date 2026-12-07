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
        self.businesses: dict[str, str] = {}  # id → business number
        self.members: dict[str, dict] = {}  # number → {id, business, role, status, label}
        self.devices: dict[str, dict] = {}  # id → {member, public_key, status}
        self.public_ids: dict[str, str] = {}  # business id → its 10-digit business ID
        self.websites: dict[str, dict] = {}  # business id → the last PUT /v1/business/website
        self.nonces: set[str] = set()
        self.down = False
        self.calls: list[tuple[str, str]] = []
        self.headers: list[dict] = []  # the headers of each call, in order

    # --- test controls

    @staticmethod
    def _number(kind: str) -> str:
        import secrets

        alphabet = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"
        return kind + "".join(secrets.choice(alphabet) for _ in range(19))

    def add_business(self) -> str:
        """A business id (its number: `business_number(id)`)."""
        import secrets

        bid = "b_" + secrets.token_hex(8)
        self.businesses[bid] = self._number("B")
        return bid

    def business_number(self, bid: str) -> str:
        return self.businesses[bid]

    def by_id(self, member_id: str) -> tuple[str, dict]:
        """(number, member) for a member id."""
        return next((n, m) for n, m in self.members.items() if m["id"] == member_id)

    def add_member(self, business: str, role: str = "owner", label=None) -> str:
        import secrets

        number = self._number("M")
        self.members[number] = {
            "id": "m_" + secrets.token_hex(8),
            "business": business,
            "role": role,
            "status": "active",
            "label": label,
        }
        return number

    def member(self, number: str) -> dict:
        from core import orvel_account

        return self.members[orvel_account.normalize_number(number)]

    def revoke(self, number: str) -> None:
        member = self.member(number)
        member["status"] = "revoked"
        self._revoke_devices(member)

    def _revoke_devices(self, member: dict) -> None:
        for device in self.devices.values():
            if device["member"] == member["id"]:
                device["status"] = "revoked"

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

    def __call__(self, method: str, url: str, body: dict | None, headers: dict | None = None):
        import secrets

        from cryptography.exceptions import InvalidSignature
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

        from core import account_tokens

        path = url.removeprefix(self.URL)
        self.calls.append((method, path))
        self.headers.append(dict(headers or {}))
        if self.down:
            raise OSError("Network is unreachable")
        if path.startswith(("/v1/members", "/v1/devices/", "/v1/business/website")):
            return self._owner_action(method, path, body, headers or {})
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

    # --- Owner actions (authorised by the business number or an Owner's device)

    def _owner_business(self, method, path, body, headers):
        from cryptography.exceptions import InvalidSignature
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

        from core import account_tokens, orvel_account

        authorization = headers.get("Authorization", "")
        if authorization.startswith("Business "):
            try:
                number = orvel_account.normalize_number(
                    authorization.removeprefix("Business "), prefix="B"
                )
            except orvel_account.AccountError:
                return None
            return next((b for b, n in self.businesses.items() if n == number), None)
        device_id = headers.get("Orvel-Device", "")
        nonce = headers.get("Orvel-Nonce", "")
        device = self.devices.get(device_id)
        if device is None or nonce not in self.nonces:
            return None
        self.nonces.discard(nonce)
        message = account_tokens.request_message(
            device_id, nonce, method, path, orvel_account.encode_body(body)
        )
        try:
            Ed25519PublicKey.from_public_bytes(account_tokens.b64d(device["public_key"])).verify(
                account_tokens.b64d(headers.get("Orvel-Signature", "")), message
            )
        except (InvalidSignature, ValueError):
            return None
        member = next(m for m in self.members.values() if m["id"] == device["member"])
        if device["status"] != "active" or member["status"] != "active":
            return None
        if member["role"] != "owner":
            return None
        return member["business"]

    def _member_json(self, number, member):
        from datetime import UTC, datetime

        return {
            "id": member["id"],
            "role": member["role"],
            "status": member["status"],
            "label": member.get("label"),
            "number_tail": number[-4:],
            "created_at": datetime(2026, 12, 1, tzinfo=UTC).isoformat(),
            "devices": [
                {"id": d, "status": v["status"], "created_at": None, "last_sync_at": None}
                for d, v in self.devices.items()
                if v["member"] == member["id"]
            ],
        }

    def _last_owner(self, business, member) -> bool:
        return not any(
            m is not member
            and m["business"] == business
            and m["role"] == "owner"
            and m["status"] == "active"
            for m in self.members.values()
        )

    def _owner_action(self, method, path, body, headers):
        import secrets

        business = self._owner_business(method, path, body, headers)
        if business is None:
            return 401, {"error": "not_authorised", "detail": "Not an Owner."}
        body = body or {}
        roles = ("owner", "manager", "staff")
        mine = {n: m for n, m in self.members.items() if m["business"] == business}
        public_id = self.public_ids.setdefault(
            business, "".join(secrets.choice("0123456789") for _ in range(10))
        )
        if (method, path) == ("GET", "/v1/members"):
            return 200, {
                "business_id": business,
                "public_id": public_id,
                "members": [self._member_json(n, m) for n, m in mine.items()],
            }
        if (method, path) == ("PUT", "/v1/business/website"):
            proof, wrapped = body.get("proof", ""), body.get("wrapped_key", "")
            if len(proof) != 43 or len(wrapped) != 80:  # 32 and 60 bytes, base64url
                return 400, {"error": "bad_request", "detail": "proof or wrapped_key"}
            self.websites[business] = dict(body)
            return 200, {"business_id": business, "public_id": public_id}
        if (method, path) == ("POST", "/v1/members"):
            if body.get("role") not in roles:
                return 400, {"error": "bad_request", "detail": "role"}
            number = self.add_member(business, body["role"], body.get("label"))
            member = self.members[number]
            return 201, {"member_id": member["id"], "member_number": number, "role": body["role"]}
        parts = path.strip("/").split("/")  # v1 members <id> [reissue]
        if parts[1] == "devices" and method == "DELETE":
            device = self.devices.get(parts[2])
            if device is None:
                return 404, {"error": "not_found", "detail": "No such device."}
            device["status"] = "revoked"
            return 204, {}
        found = next(((n, m) for n, m in mine.items() if m["id"] == parts[2]), None)
        if found is None:
            return 404, {"error": "not_found", "detail": "No such member."}
        number, member = found
        if method == "POST" and parts[3:] == ["reissue"]:
            new = self._number("M")
            del self.members[number]
            self.members[new] = member
            member["status"] = "active"
            self._revoke_devices(member)
            return 200, {"member_id": member["id"], "member_number": new}
        if method == "PATCH":
            role = body.get("role", member["role"])
            status = body.get("status", member["status"])
            if role not in roles or status not in ("active", "revoked"):
                return 400, {"error": "bad_request", "detail": "Bad change."}
            was_owner = member["role"] == "owner" and member["status"] == "active"
            losing = was_owner and (role != "owner" or status != "active")
            if losing and self._last_owner(business, member):
                return 409, {"error": "last_owner", "detail": "Last Owner."}
            member["role"], member["status"] = role, status
            if "label" in body:
                member["label"] = body["label"]
            if status == "revoked":
                self._revoke_devices(member)
            return 200, self._member_json(number, member)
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


def logo_upload(fmt="PNG", size=(300, 120), mode="RGBA"):
    """A small picture to upload as the business's logo (core.logo) in tests."""
    import io

    from django.core.files.uploadedfile import SimpleUploadedFile
    from PIL import Image

    out = io.BytesIO()
    colour = (200, 30, 30, 255) if mode == "RGBA" else (200, 30, 30)
    Image.new(mode, size, colour).save(out, fmt)
    ext = {"PNG": "png", "JPEG": "jpg", "WEBP": "webp", "GIF": "gif"}[fmt]
    return SimpleUploadedFile(f"logo.{ext}", out.getvalue(), content_type=f"image/{ext}")
