# Orvel accounts server

The small server that checks Orvel accounts: one random business number per business and one
member number per person, Mullvad-style. It stores no personal data: no names, emails, phone
numbers, business names or IP addresses; only random ids, HMACs of numbers, roles, device
public keys and labels encrypted by the app. Plan and reasons: `docs/PHASE8_ACCOUNTS.md`.

It is its own Django project (own settings, `manage.py` and requirements) and shares nothing
with the app at runtime. Running it on the VPS: `deploy/` and `docs/ACCOUNTS_SERVER.md`.

## Run it locally

```bash
cd accounts_server
python3.12 -m venv .venv && .venv/bin/pip install -r requirements-dev.txt
export ACCOUNTS_DEBUG=1 ACCOUNTS_TURNSTILE_REQUIRED=0
export ACCOUNTS_PEPPER="$(python3 -c 'import secrets; print(secrets.token_urlsafe(32))')"
export ACCOUNTS_SIGNING_KEYS="$(.venv/bin/python manage.py make_signing_key | head -1)"
.venv/bin/python manage.py migrate
.venv/bin/python manage.py runserver 127.0.0.1:8100
```

Tests: `.venv/bin/pytest` here, or `make accounts-test` from the repository root. Set
`DATABASE_URL=postgres://…` to run them on Postgres.

## Settings (environment)

| Variable | What |
|---|---|
| `ACCOUNTS_PEPPER` | HMAC key for numbers, 32+ random characters. Lose it and no number works. |
| `ACCOUNTS_SIGNING_KEYS` | `k4.secret.…` keys, oldest first, separated by spaces or new lines. The last signs tokens. |
| `DATABASE_URL` | Postgres in production; a SQLite file here if empty. |
| `ACCOUNTS_TURNSTILE_SECRET`, `ACCOUNTS_TURNSTILE_SITE_KEY` | Cloudflare Turnstile secret and public site key (the widget on `/new`); `ACCOUNTS_TURNSTILE_REQUIRED=0` switches the check off. `manage.py check` fails without both while it's on. |
| `ACCOUNTS_ALLOWED_HOSTS` | Comma-separated host names. |
| `ACCOUNTS_CLIENT_IP_HEADER` | Where rate limits read the visitor's address (default Cloudflare's `CF-Connecting-IP`; empty: the socket address). Never stored. |
| `ACCOUNTS_SYNC_DAYS`, `ACCOUNTS_READ_ONLY_DAYS` | Token limits (2 and 14), carried in every token. |
| `ACCOUNTS_SECRET_KEY` | Signs the Owner pages' sign-in cookie and CSRF tokens. Set it in production; without it a random one per process signs Owners out of the website at each restart. |
| `ACCOUNTS_SECURE_COOKIES` | `Secure` and `__Host-` cookies (default on, off with `ACCOUNTS_DEBUG=1` for local http). |
| `ACCOUNTS_OWNER_IDLE_SECONDS`, `ACCOUNTS_OWNER_MAX_SECONDS` | Owner pages sign out after 30 minutes unused and after 8 hours in any case. |
| `ACCOUNTS_WEBSITE_URL` | The public website, linked from the sign-in page; empty: no link. |

`manage.py check` fails until the pepper and signing keys are set. Run `manage.py prune` daily
to delete used challenges and old failed-try counters.

**Rotating the signing key:** run `manage.py make_signing_key` and add the new key to the
**end** of `ACCOUNTS_SIGNING_KEYS`, keeping the old ones. New tokens are signed by the new key;
`GET /v1/keys` lists every key, each endorsed by the one before, so apps that trust an older
key can learn the new one; old tokens keep verifying.

## The `/new` page

`GET /new` is the one web page before the Owner pages (step 5): Orvel's setup page opens it in
the browser. It shows the Turnstile widget; posting it creates a business and its Owner (as
`POST /v1/businesses`) and shows the business number and the Owner's member number once, with
print and copy buttons. The Owner then types the member number into the app. No cookies, never
cached, a strict Content-Security-Policy (only Cloudflare's widget and `/owner.js`).

## The Owner pages

At the site's root (`accounts.ariv24.com`), `accounts/owner.py`: the Owner types the
**business ID** (10 digits, not a secret) and the **website password**, and gets a signed
cookie holding only the business id and the sign-in time (no sessions table; 30 minutes
idle, 8 hours at most, gone when the password changes or the account closes). The password
never reaches the server: `/owner.js` turns it into a wrap key (kept in the tab) and a proof
(posted; stored as scrypt of its HMAC with the pepper), with PBKDF2 as written in
docs/PHASE8_ACCOUNTS.md, step 5b. Sign-in is limited like the API: failed tries per business
ID in the database, per address in memory (`sign_in` in `ACCOUNTS_RATE_LIMITS`).

- `/reset`: the business number sets or resets the password (and the business's name),
  through a 15-minute signed ticket; the page that shows a new account's numbers carries one
  too. The app sets it with `PUT /v1/business/website` (core/orvel_website.py).

- `/members`: the business's name and ID; each member's role, status, computers and last
  check. The name and labels are decrypted **in the browser** by `/owner.js` (HKDF of the
  business number, AES-GCM, the app's scheme in `core/orvel_members.py`): the label key comes
  wrapped under the wrap key, or from the business number typed in "Show names", and only
  keys are kept, in the tab's `sessionStorage`. Without a label, or without the key, a
  member shows as "Number ending XXXX".
- Actions: change role, new number (shown once), revoke, remove a computer, close the account
  (type the business number again). The last active Owner rule holds (`last_owner`).
- Forms are protected by Django's CSRF middleware (the API and `/new` are exempt);
  cookies are `HttpOnly`, `SameSite=Strict`, `Secure` with the `__Host-` prefix. Pages are
  never cached or framed; their Content-Security-Policy allows only `/owner.js`.

## API (`/v1/`)

JSON in and out. Binary values (keys, signatures, nonces, labels) are base64url without
padding; times are RFC 3339 in UTC; errors are `{"error": code, "detail": text}` with codes
`bad_request`, `unknown_number`, `wrong_password`, `revoked`, `bad_signature`, `bad_challenge`, `not_authorised`,
`not_found`, `last_owner`, `turnstile_failed`, `rate_limited` (429 with `Retry-After`).

| Request | Body | Answer |
|---|---|---|
| `POST /v1/businesses` | `turnstile_token`, optional `label` | 201 `business_id`, `public_id` (the business ID), `business_number`, `member_id`, `member_number`, `role` |
| `POST /v1/devices` | `member_number`, `public_key` (32-byte Ed25519) | 201 `device_id`, `member_id`, `business_id`, `role`, `token` |
| `GET /v1/challenge` | | `nonce` (one use, 5 minutes), `expires_at` |
| `POST /v1/tokens` | `device_id`, `nonce`, `signature` | `token`, or 403 `revoked` |
| `GET /v1/members` | | `business_id`, `public_id`, `members` (id, role, status, label, number_tail, created_at, devices) |
| `POST /v1/members` | `role`, optional `label` | 201 `member_id`, `member_number`, `role` |
| `PATCH /v1/members/<id>` | any of `role`, `label`, `status: "revoked"` | the member |
| `POST /v1/members/<id>/reissue` | | `member_id`, `member_number` (old number and devices revoked) |
| `DELETE /v1/devices/<id>` | | 204 |
| `PUT /v1/business/website` | `proof` (32 bytes), `wrapped_key` (60 bytes), optional `label` (the encrypted name; `null` clears it) | `business_id`, `public_id`; earlier Owner page sign-ins end |
| `POST /v1/business/close` | | `business_id`, `status: "closed"`; can't be undone |
| `GET /v1/keys` | | `current`, `keys` (kid, public_key, endorsed_by, endorsement) |

**Device signatures.** For `/v1/tokens` the device signs
`"orvel token v1\n" + device_id + "\n" + nonce`. Owner requests (members and devices) carry
either `Authorization: Business <business number>` or an Owner device's signature in
`Orvel-Device`, `Orvel-Nonce` and `Orvel-Signature` headers, over
`"orvel request v1\n" + device_id + "\n" + nonce + "\n" + METHOD + "\n" + path + "\n" + sha256_hex(body)`.
Nonces come from `GET /v1/challenge` and work once.

**Tokens** are PASETO v4.public (Ed25519), footer `{"kid": "k4.pid.…"}`, claims
`business_id`, `member_id`, `device_id`, `role`, `status`, `iat`, `sync_by`,
`read_only_after`, `kid`.

**Keys** are endorsed by signing `"orvel key v1\n" + new key's k4.public string` with the key
before it.

**Rules.** A business always keeps an active Owner (409 `last_owner`). Revoking a member
revokes its devices; reissuing gives a new number, revokes the old one and the member's
devices, and makes a revoked member active again. A closed business answers `revoked`
everywhere.

## Privacy

- No access log: the development server's request log is silenced, Django's error log goes
  through `accounts.log` (drops the request, blanks anything that looks like an address).
- Rate limits per address are counted in memory under a salted hash; failed tries per number
  or device are counted in the database under an HMAC of the number or device, with no
  address.
- Turnstile is checked without sending the visitor's address to Cloudflare.
