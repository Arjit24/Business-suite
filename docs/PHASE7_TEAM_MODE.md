# Phase 7: Team mode (bring your own database)

Status: **planned** (2026-12-02). The owner chose this model after weighing website accounts, hosted Orvel and sync. Read `docs/BUSINESS_SUITE_PLAN.md` and `CLAUDE.md` first.

## The idea

A small team shares one Orvel business by connecting every desktop install to **one Postgres database the business owns** (Neon recommended, Supabase or any Postgres also fine). The free plans cover a small business; when it grows, the business pays its database provider, not us. We never hold anyone's data, and there are no tenants to keep apart: one database = one business.

Single-computer installs don't change: local SQLite, fully offline. Team mode is opt-in and online-only.

## Security model (the reason this phase is big)

Every install runs on a staff member's own computer, so anything stored there can be read by that person. Therefore:

1. **No database password with real rights is stored on any computer.** Each Orvel user has their **own Postgres login**. Its password is derived from their Orvel password at sign-in (Argon2id with a per-user salt) and held in memory only. Signing in to Orvel = connecting to Postgres as that person.
2. **The database enforces the app's permissions.** Each Orvel role and module permission maps to Postgres grants, generated from the module manifests. Row-level security covers per-person data (own leave, own timesheets, own People record). Secrets columns (password hashes, 2FA secrets, recovery keys, backup codes, SMTP/cloud passwords) are unreadable to everyone but their owner or the Owner.
3. **Business rules the app checks are also database rules** (constraints and triggers): issued invoices can't change, stock movements and payments are append-only, stock can't go negative, invoiced time entries are locked.
4. **The database keeps its own audit trail**: triggers log every row change with the Postgres login that made it; no login can edit or delete it.
5. **HR private data is encrypted** with a business HR key that only People managers and the Owner can unwrap.
6. **Removing a person or a computer is one click**: their Postgres login is disabled at once.
7. **Recommended, not required**: office-only IP allow-lists (paid database plans).

What's left: someone who knows a person's actual password can use SQL to do what that person can already do in the app, and the database log records it. Two-step sign-in doesn't protect the direct-SQL route; team mode requires strong passwords to compensate.

### How sign-in works in team mode

- The install stores only: the database host, the database name, and a **gate login** whose single right is to call `orvel_gate.login_info(username)` (a `SECURITY DEFINER` function returning that user's Postgres role name, KDF salt and KDF parameters, or nothing). The gate login can read no tables.
- At sign-in Orvel derives the password, opens a connection as the person's role (failure = wrong password, counted by axes), then runs the normal Django check (password hash, two-step code).
- A custom database backend (subclass of Django's `postgresql` backend) picks credentials per request from a context variable set by middleware from the session; the derived secret lives in process memory keyed by session, never on disk. Restarting the app signs everyone out.
- Sessions in team mode are stored **on the install** (signed-cookie or local file sessions), never in the shared database, so nobody can read someone else's session.
- The Owner's **admin connection string** (schema owner, `CREATEROLE`) is needed for setup, migrations, creating/removing logins and resetting passwords. It's stored on the Owner's computer **encrypted with a key derived from the Owner's password**, unlocked only while the Owner is signed in there.
- Background work (daily jobs, automatic backups, migrations) runs only on an install where an Owner (or, for daily jobs, a Manager) is signed in, under a database lock so it happens once per business, not once per computer.

## Steps

Each step is one PR with tests, small commits, run on SQLite **and** Postgres (CI already runs Postgres 16). Everything Postgres-only must be a no-op on SQLite (`connection.vendor` checks, `RunSQL` guarded by vendor), so single-computer installs and the SQLite test run are unaffected. New apps go into `INSTALLED_APPS` and `testpaths`.

### Wave 1: can run in parallel (different files)

**1. Connect to a team database (desktop).** *Owns:* `suite/settings/desktop.py`, new `core/team.py`, the setup/settings pages for it.
- Settings: if a team config exists in the data folder (`team.json`: host, port, db name, gate role; never a password with rights), use Postgres with `CONN_MAX_AGE` + `CONN_HEALTH_CHECKS`, `sslmode=verify-full` (bundled CA via `certifi`). Otherwise SQLite exactly as today.
- Owner page "Set up team mode": paste the provider's connection string → test it → measure round-trip time (warn above ~80 ms: "pick a region near you") → check the database is empty or already an Orvel database → move the current SQLite data in (via the existing backup/restore path) or join the existing business.
- Store the admin connection string in the system keychain (`keyring`) for now; step 6 replaces this with the password-wrapped copy.
- "Can't reach your database" page with automatic retry instead of a server error, when the database drops.
- A guide page for creating a free Neon project (with screenshots later).
- Don't touch `desktop/launcher.prepare_database` (step 2 owns it).

**2. One database, many installs: version guard and locks.** *Owns:* `desktop/launcher.py` (database preparation), new `core/schema_guard.py`, `core/daily.py`, the auto-backup scheduling.
- At start, compare the app's migrations with `django_migrations`. Database has migrations the app doesn't know → refuse to open: "Update Orvel to keep working". App is newer → take `pg_advisory_lock`, back up (`snapshot_before_update`), migrate, release; other installs show "Your database is being updated" and retry.
- Daily jobs and automatic backups take a Postgres advisory lock and record their last run **in the database** (a small table) in team mode, so they run once per business per day, not once per computer. SQLite keeps today's file-based state.
- Tests on Postgres for the locks (two connections), and SQLite tests showing nothing changes there.

**3. Shared uploads stored in the database.** *Owns:* new app `filestore` (model `StoredFile`: name, content type, size, bytes, sha256), `core/storage.py`, the `STORAGES` setting.
- A Django storage backend that saves files in the database; used in team mode, local disk otherwise. Keep a local read cache in the data folder keyed by sha256.
- Size cap (10 MB, as `core.uploads` already says) and a page showing how much space files take.
- Uploads are included in backups and restores; a management command moves existing local files into the database when switching to team mode.

**4. Fewer queries per page.** *Owns:* views and querysets in `modules/*` and `core/views.py`; `tests/test_query_budget.py`.
- `select_related`/`prefetch_related` on lists, detail pages and the dashboard; cache the business profile, enabled modules, menu and permissions per request.
- `assertNumQueries` budget tests for the main pages (aim ≤ 15 queries each) so it can't slowly get worse.
- Load slow dashboard widgets through HTMX after the page shows.
- Don't change settings files (step 1 owns connection settings).

**5. Rules and audit trail enforced by the database.** *Owns:* new `RunSQL` migrations in `modules/orders`, `modules/inventory`, `modules/projects`, and a new app `dbaudit`.
- Constraints/triggers (Postgres only): issued invoices and bills can't change (except payment status fields the app updates), stock movements and payments are insert-only, stock levels can't go negative, invoiced time entries are locked. Each matches a rule the app already enforces; tests prove direct SQL is refused.
- `dbaudit`: a trigger on every Orvel table writes (table, row id, action, changed columns, `current_user`, time) to `dbaudit_change`; insert-only for everyone. The app's own audit log stays as it is. A page for Owners lists database changes and flags ones with no matching app audit entry.

### Wave 2: after steps 1–2 are merged

**6. A Postgres login for every person.** *Depends on 1, 2.*
- First check the free plans' limits (roles, connections) on Neon and Supabase and record them here.
- Gate role + `orvel_gate.login_info`; per-user salt table readable only by the gate function; the custom database backend and middleware described above; local sessions in team mode.
- `core.accounts` keeps Postgres in step: `add_user` creates the role, `set_password`/`reset_to_temporary`/`recover`/reset links change its password (`ALTER ROLE … PASSWORD` with the derived secret), switching a user off sets `NOLOGIN`, role changes change grants. Done with the Owner's admin connection; refused with a clear message when the Owner isn't signed in on this computer (where it needs one).
- Admin connection string encrypted with a key derived from the Owner's password; re-wrapped when the Owner's password changes.
- Team mode requires strong passwords (length and a breached-password check offline, e.g. a bundled common-password list).

**7. Database grants from the module manifests.** *Depends on 6.*
- Each `ModulePermission` and each role maps to Postgres group roles; manifests (or a small `db_access` section next to them) say which tables each permission reads or writes. A management command (run after `migrate`) applies grants so they never drift; `manage.py check` fails if a module table has no declared access.
- Column-level limits on secrets: `core_user.password`, `TwoFactor.secret`, `RecoveryKey`, `BackupCode`, mail/cloud settings.
- Row-level security for per-person data: own leave, own timesheets/timer, own People record and documents.
- Tests (Postgres): for each role, try reads/writes as that login and check the database agrees with the app.

**8. Move per-computer settings into the database.** *Depends on 6, 7.*
- In team mode, email (SMTP) and cloud backup settings live in the database (readable only by the Owner's login), so every install uses the same ones. The daily jobs already run once per business (step 2).

**9. Invite a computer, remove a person.** *Depends on 6.*
- Owner's Users page: "Invite to this team" makes a one-time invite code holding host, database name and gate login (expires in 24 hours, single use). A new install's first-start screen gets "Join a team" → paste the code → sign in.
- Users page shows each person's database login state; switching someone off disables it immediately (and ends their open connections with `pg_terminate_backend`).

**10. Encrypted HR data.** *Depends on 6, 7.*
- Move People's private fields and documents into a separate table/app storage, encrypted with a business HR key (AES-GCM via `cryptography`). The key is wrapped once per person allowed to see private data, with a key derived from their password; granting or removing `people.manage_people` adds or removes their wrapped copy. The person's own record is readable through RLS plus a per-person wrap.
- Single-computer installs use the same tables (key wrapped for the same people), so there's one code path.

**11. Documentation, website and release.**
- `help.html` team mode section, Neon setup guide, recommended IP allow-list, what the security model protects and what it doesn't (the "what's left" paragraph above, in plain words).
- Update `CLAUDE.md` commands and `BUSINESS_SUITE_PLAN.md`; release as 0.4.0.

## Left for later

- Hosted Orvel (paid) for businesses that don't want to set up a database.
- Phones and the PWA connecting to team mode.
- Working offline on a copy and syncing back.
