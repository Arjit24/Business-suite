# Phase 8: Orvel accounts (account numbers, no personal data)

Status: **in progress**. Planned 2026-12-04; steps 1 to 5 built 2026-12-05.

| Step | What | Status |
|---|---|---|
| 1 | Accounts server: numbers, devices, tokens, API | Built (see "As built: step 1") |
| 2 | Run the server on the VPS | Built; the owner runs it on the VPS (see "As built: step 2") |
| 3 | App: link to an account, sign-in tokens, offline limits | Built (see "As built: step 3") |
| 4 | App: manage people's numbers from the Users page | Built (see "As built: step 4") |
| 5 | Website: Owner pages, smaller public site | Built (see "As built: step 5") |
| 6 | Upgrading 0.3.0 installs, self-hosting, docs, release 0.4.0 | Not started |

2026-12-26: the account is now optional at first-run setup. Leave the member number empty and the business is local-only (no checks, never read-only). Adding an account to an existing business is still step 6.

Read `docs/BUSINESS_SUITE_PLAN.md`, `docs/PHASE7_TEAM_MODE.md` and `CLAUDE.md` first.

## The idea

Every Orvel install belongs to an **Orvel account**, checked by our own accounts server (a netcup VPS behind Cloudflare). Like Mullvad, an account is a **random number**: no email, no name, no phone, no password on our side.

- **One business number per business.** Made when the business is set up. It is the business's master key: the Owner keeps it (printed or in a password manager) to open the website's Owner pages, and to get back in if every Owner loses their own number.
- **One member number per person**, linked to the business's id. Each person enters theirs once on each computer they use. A member number carries a role (Owner, Manager, Staff); the server is the source of truth for who belongs to the business and their role.
- **Names stay in the app.** The server knows "member `7Q4K…` of business `b_91…` is a Manager", never who that is. Labels the Owner sees on the website are encrypted in the app with a key from the business number, which the server never holds (see "Labels").
- **The app works offline.** After the first sign-in on a computer, people sign in with their usual Orvel username and password (checked locally, as today, with two-step sign-in). The app checks back with the server every few hours when online. Offline, it warns from day 2 and becomes **read-only after 14 days**, never locked and never mid-session.

The local Orvel password stays exactly as it is: it still unlocks HR keys (`core.user_keys`) and, in team mode, derives the Postgres login (`core.team_login`). Account numbers add a check on top; they replace nothing in Phase 7.

## What the server stores, and doesn't

Stored:
- **Business:** random id, HMAC of the business number, created time, status (active, closed), plan (for later billing).
- **Member:** random id, business id, HMAC of the member number, role, status (active, revoked), an encrypted label (opaque bytes), created time.
- **Device:** random id, member id, Ed25519 public key, created time, last sync time, status.
- **Signing keys** for tokens (private key on the server only).

Not stored: names, emails, phone numbers, business names, IP addresses (no access logs; rate limits counted in memory only), anything from inside the app.

Cloudflare sees visitors' IP addresses as our provider; say so on the privacy page. Billing later will bring back some personal data at the payment provider: plan it then.

### Numbers

- 20 characters of Crockford base32 (100 random bits), shown in groups: `B7QK-4M2X-9TRD-E61H-PZ0W` for businesses, `M…` prefix for members. Typing is case-insensitive and ignores dashes and spaces, and Crockford's look-alike letters (I/L→1, O→0).
- Stored as `HMAC-SHA256(server pepper, number)`, not a slow password hash: numbers are long random secrets, so a fast keyed hash is enough and allows lookup. The pepper lives in the server's environment, not the database, so a stolen database alone is useless.
- Shown once when made. Lost numbers are not recoverable: an Owner (or the business number) **reissues** a member's number, which revokes the old one and that person's devices.
- Sign-in attempts are rate-limited per IP in memory and per number (failed tries counted in the database, then slowed down).

### Labels

The app derives a label key from the business number (`HKDF(business number, "orvel label v1")`) and encrypts each member's label ("Priya, front desk") with AES-GCM before sending it. The website's Owner pages decrypt labels **in the browser** after the Owner types the business number. The server stores only ciphertext. Apps that don't hold the business number simply don't send labels; the Owner pages then show the last four characters of the number instead.

The business number is kept on Owners' computers wrapped under the Owner's Orvel password, like the team-mode admin login (`core.team_admin`), so the app can write labels and run Owner actions without asking for it each time.

## Sign-in, step by step

**Setting up a business (first run).** The setup page gains a first step: "Create an Orvel account" (the app calls the server, shows the business number and the Owner's member number once, and asks the Owner to save them) or "I already have a business number". Creating accounts is protected from spam by Cloudflare Turnstile on the server's create endpoint, opened in the system browser (no personal data). The rest of setup is as today.

**First sign-in on a computer.** The person enters their username and password as today, then their member number. The app:
1. makes an Ed25519 key pair for this person on this computer, and locks the private key under their Orvel password (same scheme as `core.user_keys`);
2. sends the member number and the public key to `POST /v1/devices`;
3. gets back a signed **token** and stores it in the data folder.

The member number itself is not kept on the computer; the device key proves who it is from then on.

**Every sign-in after.** The local password check runs as today, the device key is unlocked, and the stored token is checked offline with Orvel's public keys built into the app. If online, the app refreshes the token in the background.

**Syncing.** While someone is signed in, the app refreshes every 4 hours: `GET /v1/challenge`, sign it with the device key, `POST /v1/tokens`. The new token carries the current role and status.

**The token** (PASETO v4.public, Ed25519) says: business id, member id, device id, role, issued at, `sync_by` (issued + 2 days), `read_only_after` (issued + 14 days), key id. Tokens are per person per computer.

**When the token is old.**
| Since last sync | What the person sees |
|---|---|
| under 2 days | nothing |
| 2–14 days | a banner: "Orvel hasn't checked your account for N days. Connect to the internet to keep working after <date>." |
| over 14 days | read-only: pages open, documents print and download, nothing can be saved (a middleware refuses unsafe methods except sign-in, sign-out and sync); a banner with a "Check now" button |

A session that's already open is never stopped; the read-only switch applies from the next request after the limit, and saving a form that was open shows a clear message instead of losing it silently (the form's data stays in the page).

**Clock changes.** The app keeps the latest time it has seen (from tokens and the local clock) in the data folder; if the computer's clock is earlier than that, the token counts as expired until the next sync. This is a business rule, not a security boundary: whoever controls the computer can edit the data folder. The server-side check that matters is revocation.

**Revoked or reissued.** On the next sync the server answers "revoked": the app signs that person out on this computer, marks the local user inactive, and forgets their device key. In team mode the Owner's app also sets their Postgres login to `NOLOGIN` at its next sync (only it holds the admin login), so removal reaches the database within hours even if the person's own computer stays offline.

**Role changes.** The token's role is applied to the local `core.User` with `assign_role` at each sync. Owners change roles in the app (step 4) or on the website (step 5); both go to the server first.

**Can't reach the server at all** (outage, firewall): same as offline. The server being down never stops anyone before the 14-day limit.

## The server

- Lives in this repo under `accounts_server/`: a small Django project (its own settings, its own `manage.py`), sharing nothing with the app at runtime. Postgres on the VPS.
- JSON API under `/v1/`, versioned; old app versions must keep working when the server updates.
- Endpoints:
  - `POST /v1/businesses` (Turnstile token) → business id, business number, Owner member number.
  - `POST /v1/devices` (member number, public key) → device id, token.
  - `GET /v1/challenge` → a one-time nonce (5 minutes).
  - `POST /v1/tokens` (device id, nonce, signature) → token, or `revoked`.
  - `GET/POST/PATCH /v1/members`, `POST /v1/members/<id>/reissue`, `DELETE /v1/devices/<id>`: Owner actions, authorised by an Owner's device signature or the business number.
  - `GET /v1/keys`: current public keys, each new key signed by the previous one (rotation).
- Owner pages at `accounts.ariv24.com` (server-rendered, same look as the website): sign in with the business number; list members (decrypted labels or last four characters), role, devices, last sync; change role, reissue, revoke, remove a device; show the business id; close the account.
- No email anywhere, so no reset flows to secure.

## Steps

Each step is one PR with tests. Steps 1 and 3 can run in parallel once this plan is merged: the API and token format above are the contract. Step 3 tests against a fake server (`core.testing`), never the real one.

### Wave 1

**1. Accounts server.** *Owns:* `accounts_server/` (new).
- Models above (UUID keys, timestamps), number generation and HMAC, Ed25519 signing keys (load from env; a management command makes one), PASETO tokens, the API, rate limits, Turnstile check (switched off in tests).
- No logging of IPs or request bodies; a test asserts the log formatter drops them.
- Tests: create business, enrol a device, refresh, revoke, reissue, role change, wrong numbers, replayed challenges, key rotation.
- Its own CI job (pytest), Postgres and SQLite.

**3. App: account link, tokens, offline limits.** *Owns:* new `core/orvel_account.py`, `core/account_tokens.py`, middleware, setup page changes, sign-in view changes, `core/testing.py` (fake server).
- Setting `SUITE_ACCOUNTS_URL` (desktop default `https://accounts.ariv24.com`; empty means local-only, see step 6). Public keys bundled in `core/account_keys/`.
- Data folder: `account.json` (business id), per-person token and locked device key (new `core.DeviceKey` model or files; decide in the step, but locked under the Orvel password either way).
- Setup step, first-sign-in step, background refresh (in the desktop loop, not in requests), banners, read-only middleware, clock check, revocation handling.
- Team mode: device keys and tokens are per computer, so they stay in the data folder, not the shared database.
- Tests for each row of the table above, with frozen time.

### Wave 2

**2. Run it on the VPS.** *Depends on 1.* *Owns:* `accounts_server/deploy/`, `docs/ACCOUNTS_SERVER.md`.
- Docker compose: the server (gunicorn), Postgres, Caddy. Only Cloudflare reaches port 443 (Authenticated Origin Pulls); SSH with keys only, firewall, automatic security updates.
- Access logs off at Caddy and in Cloudflare's own settings where possible; no analytics.
- Nightly encrypted backups of the database off the VPS (restic to R2), a tested restore written down, uptime checks with alerts, a status line on the website.
- Secrets (pepper, signing key, database password) only in the VPS environment; written down where the owner keeps them, never in the repo. Losing the pepper or signing key means every number and token stops working: back them up separately.

**4. App: people's numbers on the Users page.** *Depends on 3.* *Owns:* `core/accounts.py`, `core/account_views.py`, `templates/core/users.html`, `user_form.html`.
- Adding a user asks the server for a member number and shows it once (with a copy button and "print"); linking `core.User` to a member id (new field).
- Reissue, revoke, change role: server first, then local; refused offline with a clear message.
- Business number kept wrapped under Owners' passwords (`core.team_admin`'s scheme); labels encrypted and sent.
- Team mode: the Owner's app applies revocations and role changes from the server to Postgres logins at each sync (`core.team_roles`).
- The last Owner rule holds on the server too.

**5. Website.** *Depends on 2.* *Owns:* `accounts_server` Owner pages and `website/`.
- Owner pages listed above, labels decrypted in the browser (vendored JS crypto, no CDN).
- Public site: keep the pitch, download, privacy page and help; move release details and anything else the owner marks behind the Owner pages. A "Sign in" link to the Owner pages.
- Privacy page: what the server stores and doesn't, Cloudflare as provider, no recovery for lost numbers.

**5b. Website sign-in with a business ID and password.** *Depends on 5.* *Owns:* `accounts_server` Owner pages and sign-up, `core/orvel_website.py`, `website/`.
- The Owner pages are opened with a short, public **business ID** (10 digits, `48210-93756`) and a **website password**, not the business number. The business number becomes the way to set or reset the password (no email, so nothing else can prove it's the Owner). An Owner who keeps the business number in the app can also set it there.
- The signed-in page shows the **business name** with the ID, above what's already there (members, computers, close). The name is encrypted like labels, so the server still can't read it.
- **The password never reaches the server.** The browser (or the app) derives 64 bytes from it: `PBKDF2-HMAC-SHA256(password, salt = "orvel website v1\n" + business ID, 600 000 rounds)`. The first 32 are a **wrap key** that stays in the browser; the last 32 are the **proof** the server checks (stored as scrypt with its own salt). The browser keeps the label key wrapped under the wrap key on the server (`AES-256-GCM`, associated data `"orvel label key v1"`), so signing in with the password opens names and labels without typing the business number.
- **Reset** (`/reset`): type the business number (the browser derives the label key from it, as today), then a new password and the name; the server takes them with a 15-minute ticket from the first step. Changing the password signs out every earlier sign-in (cookies older than it are refused).
- **Sign-up** on the website's main page ("Create an account" → `/new`); the page that shows the numbers also asks for the name and a password, so the Owner can sign in to the website at once.
- API: `PUT /v1/business/website` (authorised like the other Owner actions) takes `{proof, wrapped_key, name}` and answers the business ID; the app's Users → Business number page uses it.

**Later: modules from the website.** Feasible, kept for when plans arrive (billing decides which modules a business may use, and the website is the natural place to change that). Sketch: the server keeps the list of module keys switched on per business; the token (or the sync answer) carries it; the Owner's app applies it at its next check with `core.modules.enable`/`disable` (dependency rules as in the app), last change winning against changes made in the app. Costs: it can take hours (or the offline limit) to reach a computer, and the server then knows which modules a business uses, which the privacy page must say.

**6. Upgrading, self-hosting, release.** *Depends on 3, 4.*
- 0.3.0 installs: after updating, the Owner is asked to create or link an account; everyone else is asked for their number at their next sign-in. Until the Owner does, the app works as today for 30 days, then the read-only rule applies.
- Self-hosting: `SUITE_ACCOUNTS_URL` empty means local-only (no account checks), the default for `suite.settings.server` and Docker. Anyone may run `accounts_server` themselves and point the setting (and bundled keys, via `SUITE_ACCOUNTS_KEYS`) at it.
- Help page, README, CLAUDE.md, this file's "as built" notes; version 0.4.0.

## As built: step 1 (accounts server)

`accounts_server/` (README there has the full API). Choices the plan left open, which step 3
and step 5 build against:

- **Numbers are 20 characters including the kind letter** (`B` or `M` + 19 random, 95 bits),
  as in the example above, not 20 random characters plus a letter. The server also keeps the
  **last four characters** of each member number (`number_tail`) so the Owner pages can show
  them without a label; 75 bits stay secret.
- **Encoding:** binary values in JSON are base64url without padding; times RFC 3339 UTC;
  errors `{"error": code, "detail": text}`.
- **Device signatures:** `/v1/tokens` signs `"orvel token v1\n{device_id}\n{nonce}"`. Owner
  requests send `Authorization: Business <number>`, or `Orvel-Device`/`Orvel-Nonce`/
  `Orvel-Signature` headers signing `"orvel request v1\n{device_id}\n{nonce}\n{METHOD}\n{path}\n{sha256 hex of body}"`,
  with a nonce from `/v1/challenge` (one use). Only active Owners' devices may act.
- **Revoke** is `PATCH /v1/members/<id>` with `{"status": "revoked"}`; revoking revokes the
  member's devices. **Reissue** keeps the member id and role, revokes the old number and
  devices, and makes a revoked member active again. The last active Owner can't be demoted or
  revoked (409 `last_owner`), checked under a lock on the business row.
- **Tokens:** PASETO v4.public, footer `{"kid": "k4.pid.…"}` (PASERK id), claims
  `business_id, member_id, device_id, role, status, iat, sync_by, read_only_after, kid`.
  Written with `cryptography` directly (no PASETO library) and checked against the official
  test vectors.
- **Keys:** `ACCOUNTS_SIGNING_KEYS` holds `k4.secret.…` keys oldest first; the newest signs.
  `GET /v1/keys` lists them with each key endorsed by the one before (signature over
  `"orvel key v1\n" + k4.public string`). `manage.py make_signing_key` makes one.
- **Limits:** per address in memory (a salted hash of the address, per worker process); failed
  tries per number or device in the database (`FailedAttempt`, keyed by an HMAC; after 5,
  doubling waits up to an hour). `manage.py prune` clears old challenges and counters.
- **Turnstile** is checked without sending the visitor's address. Not built here: an endpoint
  to close a business (step 5).
- **`/new`** (added after step 1, `accounts/pages.py`): the page the app's setup links to. It
  shows the Turnstile widget (`ACCOUNTS_TURNSTILE_SITE_KEY`), creates the business like
  `POST /v1/businesses`, and shows the business number and the Owner's member number once,
  with print and copy buttons. No cookies; `Cache-Control: no-store`; a strict
  Content-Security-Policy allowing only Cloudflare's widget and one script by nonce. The
  `create_business` rate limit covers it. `manage.py check` fails without both Turnstile keys
  unless Turnstile is off (accounts.E003). Reloading the numbers page re-posts the form and
  makes another account (browsers ask first); the abandoned one is harmless.
- **Logs:** no access log; `accounts.log` drops the request from records and blanks anything
  that looks like an IP address (tested).
- Tests: `make accounts-test` (or `pytest` in `accounts_server/`), own CI job on SQLite and
  Postgres.

## As built: step 2 (running it on the VPS)

`accounts_server/deploy/` and the runbook `docs/ACCOUNTS_SERVER.md` (host setup, Cloudflare
settings, deploying, backups, monitoring, keys). Built and tested locally; the VPS and
Cloudflare steps are for the owner to run (listed in the runbook).

- **Stack** (`compose.yml`): `app` (the image from `deploy/Dockerfile`; `migrate` on every
  start, then gunicorn), `db` (Postgres 16 on an internal network with no way out), `jobs`
  (`manage.py prune` once a day), `caddy` (the only published port, 443), `restic` (backups,
  run on demand). New `GET /healthz` answers `ok` when the database does (container health
  check, uptime monitor). gunicorn is pinned in `requirements.txt`.
- **One gunicorn worker with 8 threads**, so the in-memory rate limits count each request once.
- **Only Cloudflare connects:** Caddy uses a Cloudflare Origin CA certificate and requires
  Cloudflare's origin-pull client certificate (Authenticated Origin Pulls, zone-wide to start;
  per-hostname is written up as the stronger option). `host/cloudflare-firewall.sh` also lets
  only Cloudflare's ranges reach 443, in Docker's `DOCKER-USER` chain (ufw doesn't see Docker's
  ports). `CF-Connecting-IP` is trusted for that reason and used only for rate limits; Caddy
  drops `X-Forwarded-For`.
- **No access logs:** gunicorn's off (its error log goes through `accounts.log`'s formatter);
  no `log` directive on the Caddy site; Caddy's error log keeps errors only and deletes
  addresses, ports, headers and TLS details. Checked by hand: errors through the stack name no
  address.
- **Secrets** only in `deploy/.env` on the VPS (`env.example` has placeholders, `.env`,
  `certs/` and `local/` are ignored by git). Values must not contain `$`; `openssl rand -hex`
  makes safe ones. The runbook says how to back up `.env` apart from the database backups.
- **Backups:** `backup.sh` streams `pg_dump` into restic on R2 (nothing on the VPS disk),
  keeps 14 daily, 8 weekly and 12 monthly, reads back 10% each night, pings a dead-man's switch
  (`BACKUP_PING_URL`); a systemd timer runs it at 03:30 UTC. `restore.sh --check` restores into
  a scratch database and compares row counts (the monthly drill); `--live` replaces the live
  database. Tried locally: check, live restore, and a new empty stack restored from the
  repository.
- **CI:** the `accounts-server-image` job builds the image, starts the stack with stand-in
  certificates (`test-certs.sh`) and runs `smoke-test.sh` (`/healthz`, `/v1/keys`,
  `/v1/challenge` through Caddy; refused without the client certificate).
- **The production key reaches the app by hand:** after the owner makes the signing key on the
  VPS, its `# public:` line (`k4.public.…`, also listed by `GET /v1/keys`) goes in
  `core/account_keys/production.pub` in a reviewed commit. Until then the app stays
  local-only (step 3). Runbook section 3.
- **On a shared VPS** (added at deployment): `ACCOUNTS_HTTPS_PORT=8443`, a Cloudflare Origin Rule
  to that port, and `ORVEL_ACCOUNTS_PORT` so `cloudflare-firewall.sh` filters only that port;
  runbook section 1, "Sharing a VPS".
- **Deployed 2026-12-06** on the shared VPS (port 8443 behind Cloudflare). Its key,
  `k4.pid.yHg1XMRVzYEF8KkqpOT6GQ5EibgoQ5Uzi77eCVJ4hB2-`, ships as
  `core/account_keys/production.pub`, so the desktop app's accounts are on from that release.
- **Left for step 5:** the status line on the website (the uptime monitor's status page or
  badge can feed it).

## As built: step 3 (the app)

- **Modules.** `core/account_tokens.py` (PASETO v4.public verification, trusted keys, rotation, device signatures; checked against `pyseto` both ways), `core/orvel_account.py` (linking, enrolment, refresh, status, revocation, roles, clock), `core/account_middleware.py` (`AccountMiddleware` and the banner context processor), `core/account_link_views.py` (member-number page `/accounts/member/`, "Check now" `/accounts/check/`). Fake server: `core.testing.FakeAccountsServer` with `core.testing.frozen(...)` for time.
- **Wire format: the server's** (`accounts_server/README.md`, PR #28). Token claims `business_id`, `member_id`, `device_id`, `role`, `status`, `iat`, `sync_by`, `read_only_after`, `kid`; footer `{"kid": "k4.pid.…"}`, and the claims' `kid` must match it. Keys are PASERK `k4.public.…` strings named by their `k4.pid`, which the app recomputes rather than trusting a name. `GET /v1/keys` endorsements are the previous key's signature over `"orvel key v1\n" + k4.public string`. The device signs `"orvel token v1\n" + device_id + "\n" + nonce`. Numbers are 20 characters including the B or M. Answers: `POST /v1/devices` 201 with `device_id`, `business_id` and `role` (checked against the token); 401 `unknown_number`; 403 `revoked`; 429 `rate_limited`. From `POST /v1/tokens`, 403 `revoked` or 404 `not_found` (device removed) count as revoked, while 401 `bad_challenge`/`bad_signature` count as "couldn't check". `core/tests/test_account_tokens.py` pins a token and a rotated key listing made by the server's own signing code.
- **The `/new` page** the setup step links to (Turnstile, then both numbers shown once) is built on the server in PR #32.
- **Business link in the database, not `account.json`.** The business id is `BusinessProfile.orvel_business_id`, so a team's other computers and restored backups see it. Everything per computer stays in the data folder's `orvel-account/` (`SUITE_ACCOUNTS_DIR`): `people/<user id>.json` (device id, member id, the device key locked under the Orvel password with Argon2id + AES-GCM like `core.user_keys`, the latest token, last sync), `clock.json`, `keys.json` (learned keys). Never in the shared team database. The member number is not kept.
- **Setup.** When accounts are on, the setup form gains a first fieldset: "Create an Orvel account" opens `<SUITE_ACCOUNTS_URL>/new` in the browser (the server's Turnstile page, which shows both numbers), then the Owner types their member number. On "Finish" the app enrols first and saves nothing if the server refuses, is unreachable, or the number isn't an Owner's. The business number isn't asked for yet: keeping it wrapped for labels and Owner actions is step 4.
- **First sign-in on a computer.** Signing in opens the person's device key (or makes one, locked under the password they just typed) and holds it in memory; `AccountMiddleware` sends them to the member-number page until this computer is enrolled. After a restart with the session still open, that page (and "Check now") also asks for the password.
- **Refresh.** `desktop/launcher.py` runs `orvel_account.refresh_due()` every 5 minutes, refreshing anyone signed in here whose token is 4 hours old; a sign-in wakes it at once. Requests never call the server except enrolment and "Check now", which the person asks for. People idle past the session limit drop out of the loop.
- **Offline table.** Under 2 days nothing; 2–14 days a banner with the date; from 14 days (or a token that can't be checked, or a clock more than 5 minutes behind the latest time seen) read-only: unsafe requests get a 409 page saying nothing was saved and to go back (the form is still there); HTMX saves are answered with `HX-Reswap: none` and an alert. Allowed while read-only: sign-in/out, two-step code, member page, Check now, password change, unlock. A successful sync resets the clock record.
- **Revocation.** A "revoked" answer marks the person revoked on this computer (device key and token forgotten, opened keys dropped); the next request signs them out. Outside team mode the local account is switched off too (never the last Owner). In team mode switching the database login off is the Owner app's job (step 4).
- **Roles.** The token's role is applied with `assign_role` at enrolment and each sync, outside team mode only (team mode: step 4), never demoting the last Owner.
- **Passwords.** Changing your own password relocks the device key; a reset by someone else (or a key not open here) forgets the device, and the person enters their member number again.
- **Local-only.** `SUITE_ACCOUNTS_URL` is empty in base, server (Docker) and test settings; the desktop default is `https://accounts.ariv24.com`. Accounts also stay off while no server key is trusted (`core/account_keys/` ships empty until step 2 adds the production key) and for a business that isn't linked (0.3.0 installs; step 6 adds linking them).

## As built: step 4 (people's numbers on the Users page)

- **Modules.** `core/orvel_members.py` (labels, the kept business number, signed Owner requests: `add_member`, `reissue`, `change`, `members`); `core/accounts.py` calls it first and changes the local user only after the server agreed (`add_user`, `update_user`, `switch_off`, new `give_member_number`, `sync_orvel_members`/`apply_orvel_members`). Step 3's modules gained only what this needed: headers through the transport (`_transport(method, url, body, headers)`, body bytes from `orvel_account.encode_body`), `account_tokens.request_message`/`sign_request`, and the fake server's Owner actions (`FakeAccountsServer.business_number`, `by_id`, `headers`).
- **The link.** `core.User.orvel_member_id` (migration 0016; unique when set; readable by every team login, writable by Owners). Set when an Owner adds someone or gives them a number, and at a person's own enrolment if it was empty (outside team mode, or an Owner's own row). The number itself is never kept.
- **Pages.** Adding a user shows the temporary password and the member number once (grouped `MXXX-XXXX-…`, Copy and Print buttons: `data-copy`/`data-print` in `suite.js`). A person's page has "Give a new member number" (reissue; makes one if they have none) shown once on `core/member_number.html`; it also switches a switched-off person back on, since the server reactivates the member. Switching someone back on through the form is refused while their number is revoked. The Users page shows who has a number and links to "Business number" (`/settings/users/business-number/`).
- **Server first.** Role change, switch off and reissue send `PATCH /v1/members/<id>` (`role`, `status: "revoked"`, and the label when known) or `POST …/reissue` before touching the local user; offline or refused, the page says so and adds "Nothing was changed". Adding someone revokes the new member again if the local account then fails. A name change alone sends a new label but is never refused for it. The local last-Owner rule runs first; the server's 409 `last_owner` shows as "Orvel's account server says this is the business's only active Owner…".
- **Authorising.** Each Owner request is signed by the Owner's device on this computer (held key, a token with role `owner` for this business), with a nonce from `GET /v1/challenge`; the signed path is the URL path including any prefix of `SUITE_ACCOUNTS_URL`. If there's no such device, or the server answers 401/403 to it, the request goes again with `Authorization: Business <number>` when this Owner keeps the business number here.
- **The business number** is kept in `orvel-account/business-number.json` (0600), one entry per Owner username: `{"username", "salt", "time_cost", "memory_cost", "parallelism", "data"}`, `data` = AES-GCM under Argon2id(Orvel password, salt) with context `orvel-business-number:<username>` (`core.user_keys.encrypt`, the same KDF parameters as `core.team_admin`). The Owner types it once on the Business number page (checked against the server with `GET /v1/members`); it's opened at each sign-in and held in memory only while their device key is. Their own password change re-locks it; a reset by someone else, an emailed reset link, losing the Owner role or being switched off removes it.
- **Labels (the scheme step 5 decrypts in the browser).** Text: "First Last (username)", or the username alone, at most 200 characters, UTF-8.
  - key = HKDF-SHA256(input key material = the business number normalised: 20 characters, upper case, no dashes or spaces, starting with B, as ASCII bytes; salt = none, i.e. 32 zero bytes; info = the ASCII bytes `orvel label v1`; length = 32 bytes);
  - nonce = 12 random bytes; ciphertext = AES-256-GCM(key, nonce, plaintext, no associated data), which is the encrypted text followed by the 16-byte tag;
  - `label` = base64url without padding of nonce ‖ ciphertext.
  Apps without the business number send no label. `core/tests/test_orvel_members.py::test_label_scheme_round_trip` checks the scheme by hand.
- **The Owner's sync.** After an Owner's token is refreshed in the desktop loop (`refresh_due`), the app reads `GET /v1/members` and applies to people here with a member id: revoked → switched off (`_switch_off_here`: inactive, keys forgotten, team mode `NOLOGIN` and connections ended), a different role → `assign_role` (team mode: `db_grants.sync_person`). Never the last active Owner; never switches anyone on. In team mode it runs as the Owner's own login and needs their admin login held here, otherwise it logs "no admin login held here"; the token-based role step of step 3 stays off in team mode (and no longer reads the users table on the gate login).
- **Revoked on this computer.** Signing in again after a "revoked" answer starts over with a new device key, so a person given a new number can enrol it (step 3 kept them stuck).
- Tests: `core/tests/test_orvel_members.py` (add, reissue, revoke, role change, offline, last Owner on both sides, labels, the business number, fallback authority, the sync, and team-mode logins on Postgres).

## As built: step 5 (Owner pages and website)

- **Owner pages** at the accounts server's root (`accounts_server/accounts/owner.py`, templates beside `/new`'s, same look). Sign in with the business number: checked by `services.owner_by_business_number` (failed tries per number in the database, per-address limit `sign_in` in memory, nothing about the visitor stored or logged). The answer is a cookie signed with `ACCOUNTS_SECRET_KEY` holding only `{business id, sign-in time}`: no sessions table, 30 minutes idle (renewed by each page), 8 hours at most, `HttpOnly`, `SameSite=Strict`, `Secure` and `__Host-` (off only with `ACCOUNTS_DEBUG`). A closed business ends it at the next page. The business number is never kept, not even in the cookie.
- **Pages:** `/members` (business id; each member's role, status, computers with when they were added and last checked, last check overall; labels or "Number ending XXXX"), change role, new number (shown once, `no-store`), revoke, remove a computer, `/close` (type the business number again). Messages travel as fixed codes in the redirect (`?done=role`, `?error=last_owner`), never data. Adding people stays in the app (names live there).
- **Labels in the browser:** `/owner.js` (served by the server itself, no library) implements step 4's scheme with WebCrypto. The sign-in form derives the label key before posting and keeps only the key in the tab's `sessionStorage`; sign-out and closing clear it. In another tab, a "Show names" box takes the business number locally (never sent). `accounts/tests/fixtures/labels.json` was made with the app's `core.orvel_members.encrypt_label`; tests open it with Python and with `owner.js` under Node (CI runners have Node; skipped without it).
- **Closing:** `services.close_business` (business closed, every member and device revoked, labels deleted, under a lock) and `POST /v1/business/close` (authorised like the other Owner actions; 200 `{"business_id", "status": "closed"}`). Afterwards every endpoint answers 403 `revoked`. The existing API is unchanged.
- **CSRF:** `CsrfViewMiddleware` is on; the API and `/new` were already `csrf_exempt`, so only the Owner pages' forms need the token (W003 no longer silenced). Pages send `Referrer-Policy: same-origin`, not `no-referrer`, because browsers send `Origin: null` with forms under `no-referrer` and Django refuses that. CSP: `script-src 'self'`, no framing.
- **Settings:** `ACCOUNTS_SECRET_KEY` (now in `deploy/env.example` and compose; without it a restart signs Owners out), `ACCOUNTS_SECURE_COOKIES`, `ACCOUNTS_OWNER_IDLE_SECONDS`/`MAX_SECONDS`, `ACCOUNTS_WEBSITE_URL` (the "read about Orvel" link).
- **Website:** new `privacy.html` (what the server keeps and doesn't, Cloudflare, no recovery of lost numbers, the website cookie, closing). "Sign in" in the nav of every page and "Privacy" in the footers; `build.py --accounts URL` (default `https://accounts.ariv24.com/`). Nothing was moved behind the Owner pages: release details stay public until the owner marks what should move. Help's opening line no longer says there's no online account.
- **Left for later:** the status line on the website (step 2's note); help and README text about numbers, and "link this data to a new account" which the privacy page mentions (step 6).

## Open questions

1. **Cost per business:** is the account free for now? (Assumed yes; billing is later.)
2. **Read-only after 14 days:** right number? It's one setting on the server (carried in the token), so it can change without an app update.
3. **Owners losing every number and the business number:** the business can't be recovered on the server; its data is still on its own computers. Is a new account plus re-linking the data enough? (Assumed yes: step 6 adds "link this data to a new account".)
