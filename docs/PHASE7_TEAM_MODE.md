# Phase 7: Team mode (bring your own database)

Status: **in progress**: steps 1–9 are built and merged; step 10 is built (PR #23); 11 is left.

| Step | What | Status |
|---|---|---|
| 1 | Connect to a team database | Merged (#15) |
| 2 | Version guard and locks | Merged (#14) |
| 3 | Uploads stored in the database | Merged (#13) |
| 4 | Fewer queries per page | Merged (#16) |
| 5 | Database rules and audit trail | Merged (#17) |
| 6 | A Postgres login per person | Merged (#18) |
| 7 | Database grants from the module declarations | Merged (#20) |
| 8 | Per-computer settings into the database | Merged (#22) |
| 9 | Invite a computer, remove a person | Merged (#19) |
| 10 | Encrypted HR data | Built (#23) |
| 11 | Documentation, website and release | Not started |

Planned 2026-12-02. The owner chose this model after weighing website accounts, hosted Orvel and sync. Read `docs/BUSINESS_SUITE_PLAN.md` and `CLAUDE.md` first.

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

**Step 6 as built (2026-12-02).**

*Free-plan limits (checked 2026-12-02 in the providers' docs).*
- **Neon Free:** 500 roles per branch; roles can be made with plain SQL (`CREATE ROLE … LOGIN PASSWORD …`) by the project owner (`neon_superuser` has CREATEROLE); passwords must have at least 60 bits of entropy and pre-hashed (SCRAM) passwords are refused. The 0.25 CU compute has `max_connections` 112, 7 reserved: about 105 direct connections. The compute suspends after 5 minutes idle (can't be turned off on Free), so the first page after a pause is slower. The pooled (`-pooler`) host can't hold the advisory locks of step 2: use the direct host.
- **Supabase Free (Nano):** 60 direct connections; the Supavisor pooler takes 200 clients with a pool of 15. `postgres` can create login roles with SQL. No role limit is documented. Not verified yet: whether the free direct connection is IPv6-only, and whether the pooler accepts per-person logins (it expects `user.projectref` names, which Orvel doesn't add). Recommend Neon.
- **Fit:** each install keeps at most one connection per busy server thread (waitress runs 8) for up to 5 minutes (`CONN_MAX_AGE`), plus a short-lived one at each sign-in. A desktop window rarely keeps more than 2–3 busy, so about 10 computers fit Supabase's 60 and 25–30 fit Neon's 105; roles are far from any limit. Lowering the thread count in team mode is the lever if a team grows.

*What was built.* Migration `core/0010_team_gate` (schema `orvel_gate`: `login` and `setting` tables nobody can read, `login_info` and `change_own_login` functions); `core.team_roles` (roles named after the database, so two businesses on one server never share one: `<db>_gate`, `<db>_member`, `<db>_u_<id>`); `core.team_login` (Argon2id derivation, `Login` in memory keyed by a random token in the session, the middleware, `acting_as`); `core.db_backends.team` (switches login per request, refuses to switch inside a transaction); `core.team_auth.TeamBackend`; `core.team_admin` (the admin string in `team-admin.json`, AES-GCM under Argon2id keys from the Owner's password and recovery key); team mode settings (`core.team.other_settings`: file sessions in the data folder, axes counting in memory, `TeamBackend`); `core.passwords.TeamModeLengthValidator` (12 characters; Django's bundled 20,000 common passwords were already refused everywhere).

*Where the design changed.*
- **Until step 7 every person's login can read and write every app table** (through `<db>_member`), as the app itself could. The database doesn't enforce roles or hide secret columns yet; role changes change nothing in Postgres yet.
- **Migrations can't run at start-up**: the install has only the gate login until someone signs in. The version check runs at sign-in instead; if the database needs updating, an Owner whose admin login is unlocked updates it then, and everyone else is refused with "the Owner needs to sign in once". Background jobs run as a signed-in Owner (backups) or Manager (daily jobs) on that install, and are skipped when nobody is.
- **Emailed reset links can't work in team mode**: the page the link opens has no way into the database (only the gate). They are switched off; the Owner resets the password instead.
- **The recovery key works only on the computer holding its copy of the admin login**, and that copy exists only for keys made while the admin login was unlocked. After moving in, the Owner makes a new recovery key.
- **Moving in can't keep other people's passwords**: their database logins need the password itself, which the app never knows. Everyone but the Owner who moves gets a temporary password, shown once.
- **Joining doesn't keep the admin string** (it would have to be locked with a password of a user not signed in yet). An Owner keeps it on any computer later: Team mode → "Keep it here" (pasted again, locked with their password).
- **Signing in in team mode never touches the database before the password is proven**: the sign-in page shows the business name from `team.json`, and first-run setup is skipped.
- **Ending connections**: on Postgres 16 a CREATEROLE admin isn't a member of the roles it makes, so `pg_terminate_backend` may be refused. Orvel grants each person's role to the admin when creating it (best effort); `NOLOGIN` and the app's own `is_active` check stop new work either way.
- **Passwords reach the server inside `CREATE/ALTER ROLE`** (over TLS), since Neon refuses SCRAM hashes; a provider logging DDL would see derived secrets (not Orvel passwords).
- **Restoring a backup in team mode** runs as the admin login (people's logins can't empty tables). People whose password changed since the backup was made then need a reset from the Owner: their database login keeps the newer password. Left for later: re-making logins after a restore.
- **Demoting an Owner** removes their copy of the admin login on this computer only. They may have it on their own computer, and may know it from the provider: change the database owner's password at the provider (and keep it again under the remaining Owners' passwords).

**7. Database grants from the module manifests.** *Depends on 6.*
- Each `ModulePermission` and each role maps to Postgres group roles; manifests (or a small `db_access` section next to them) say which tables each permission reads or writes. A management command (run after `migrate`) applies grants so they never drift; `manage.py check` fails if a module table has no declared access.
- Column-level limits on secrets: `core_user.password`, `TwoFactor.secret`, `RecoveryKey`, `BackupCode`, mail/cloud settings.
- Row-level security for per-person data: own leave, own timesheets/timer, own People record and documents.
- Tests (Postgres): for each role, try reads/writes as that login and check the database agrees with the app.

**Step 7 as built (2026-12-02).**

*What was built.* Each app declares its database access in a `db_access.py` next to its models (`core.db_access`: `read`, `write`, `grant`, `Policy`, `functions`; core's own file also covers Django's and axes' tables and `django_migrations`). Grantees are `EVERYONE`, a `Role` (that role and up), a manifest permission, or `NOBODY` (admin only). `manage.py check` fails when a table has no declaration (core.E020) or one names an unknown permission, model or column (E021/E022). `core.db_grants.apply` (after every `migrate` on a team database, at install and move-in, and `manage.py db_grants`) makes group roles `<db>_owner/_manager/_staff` and `<db>_p_<app>_<codename>`, revokes everything on the schema from them, then grants what's declared, so nothing drifts and a new table is closed until declared. Role groups are members of the permission groups their Django groups hold, and each login of its role group (superusers: Owner and every permission), so the database follows `has_perm` exactly; `accounts.add_user/update_user` re-sync a login when an Owner changes a role. Migration `core/0011_team_identity` adds `orvel_gate.login.user_id`, `orvel_gate.user_of(role)` (whose rows are whose, for policies) and `orvel_gate.password_of(id)`. Tests: on Postgres every signed-in test-client request runs `SET ROLE` as a stand-in for the person's login (`core.testing`, root `conftest.py`), so the whole suite checks app flows under the grants; `core/tests/test_db_grants.py` checks each role's reads and writes and the row-level rules.

*Where the design changed.*
- **Declarations live in `db_access.py`, not in the manifests**, and are about flows, not pages: a permission also gets what the services it calls write in other modules (CRM's `manage_crm` may write draft orders documents, as a CRM user can make a quote; `invoice_time`, `manage_expenses` and `manage_appointments` likewise). Modules declare that with helpers from the other module's `db_access` (`making_documents`, `moving_stock`, `reading_contacts`), never its models.
- **Owners read every table** (except sessions and axes, which team mode keeps on each computer), since backups run as the Owner's login: that includes other people's password hashes and two-step secrets, as the design allowed.
- **Password hashes**: Staff and Managers have no privilege on `core_user.password`; while a connection may not read it, the team database backend reads it through `orvel_gate.password_of(id)` (their own hash, NULL for anyone else), so `select_related` users and the session check keep working. People may change only their own row's password/last-login columns.
- **Two-step secrets, backup codes, recovery keys**: row-level security, own rows (Owners: all). Recovery keys are written only by Owners.
- **Mail and cloud-backup settings** are files in the data folder, not tables, so there is nothing to limit until step 8 moves them into the database.
- **People**: the private columns (address, personal email/phone, birthday, emergency contact, notes) are readable by `manage_people` only; a person reads their own through `people_private(employee id)` (never the notes). `employment`, `starts_on` and `ends_on` stay readable to the directory in the database (lists filter on them), though the app shows them only to Managers and the person. Documents: row-level security, own or `manage_people` (the files themselves, in `filestore` after step 3, aren't covered: step 10 encrypts them).
- **Leave**: requests are readable by the person, their manager in People and `approve_leave` holders only; who's off comes from a new `leave_timeaway` view (approved dates without kind or reason, on SQLite too). A person may only ask for themselves (pending, unless the kind needs no approval) and only cancel their own; deciding needs a manager or approver, never on one's own request.
- **Time entries**: everyone with `view_projects` reads logged hours (project pages show them) but not someone else's running timer; only the person or `manage_projects` changes an entry, `invoice_time` marks logged ones invoiced. **Expenses** got the same treatment: own unless `view_expenses` (or `view_reports`, for totals).
- **Defaults made on first use** (CRM stages, expense categories, kinds of leave) are now made by migrations, since in team mode only Managers may add them; singleton settings rows may be inserted by anyone who reads them (one row only).
- **Changing someone's role in team mode needs the admin login** (like switching someone off). If the app's transaction fails after the database was changed, the login keeps its new groups until the next `migrate` or `manage.py db_grants`. Changing a role's permissions (no page for it yet) needs `manage.py db_grants` too.
- **Change log and uploads** (steps 5 and 3): `dbaudit_change` is readable by Owners only and nobody may write it directly (triggers add to it through a SECURITY DEFINER function, also for the `orvel_gate` sign-in tables, which stay closed to everyone). `filestore_storedfile` is readable by everyone signed in (pages check access to the record a file belongs to); only those who upload (`record_expenses`, `manage_inventory`, `manage_people`, Owners) may add or remove files.
- The public booking page has no database login in team mode at all.

**8. Move per-computer settings into the database.** *Depends on 6, 7.*
- In team mode, email (SMTP) and cloud backup settings live in the database (readable only by the Owner's login), so every install uses the same ones. The daily jobs already run once per business (step 2).

**Step 8 as built (2026-12-02).**

*What was built.* `core.shared_settings` is the one place `core.mailer` and `core.cloud_backup` load and save their settings: the files in the data folder (`SUITE_EMAIL_CONFIG`, `SUITE_CLOUD_BACKUP_CONFIG`) on single-computer installs and servers, as before; in team mode the model `core.SharedSetting` (migration `core/0013_shared_settings`), one row per kind with three JSON columns: `value` (the settings), `secret` (the mail password; the storage secret key and the derived encryption key) and `status` (the last cloud backup, which the app notes as it works). Callers still see one dict. Moving in (`team.move_in`) copies both files into the team database in the same transaction as the data, and the move's audit entry lists them.

*Who can read them* (`core/db_access.py`): Owners read and write everything. Everyone else reads only the email row (row-level security) and only its `id`, `name`, `value`, `status` and timestamps (column grants): the server, who mail is from and the reminder choices, which the "Email" page of a document shows and the daily jobs need. The `secret` column and the whole cloud-backup row are Owners' only. `shared_settings.can_read_secrets()` asks the database (`has_column_privilege`), and `load()` leaves the secret keys out for a login that can't read them.

*Email from computers without the password* (the decision): rather than skipping, an email asked for by anyone whose login can't read the password waits in `core.OutgoingEmail` (migration 0013) and an Owner's computer sends it. That covers Staff and Managers emailing a document and a Manager's computer running the daily jobs (overdue reminders, CRM follow-ups): the jobs need no secrets, they run as before and their lines say "(waiting for an Owner's computer to send it)". `mailer.send` returns False when the email waits; the document page says it will go from an Owner's computer. The desktop app's background loop runs every 5 minutes in team mode (hourly otherwise) and, where an Owner is signed in, sends what waits (`mailer.send_waiting`, under a database lock so two Owners' computers don't send the same email), deleting each once sent; a failing one is tried 5 times, then kept. Owners see what waits on Settings → Email, with "Send now", "Try again" and "Discard". The audit log has one entry when an email is left waiting and one when it is sent (with who asked).
- Grants: Managers (daily jobs) and `orders.manage_orders` may only INSERT, and row-level security makes `asked_by_id` the person's own id; only Owners read, change or delete waiting emails. Someone with that right who knows their password can, with SQL, leave any email (with any attachment) to be sent from the business's address. The app already lets them write the text of an email to anyone; the audit log names them.
- Nothing is sent while no Owner has Orvel open: emails wait (the page shows them). A business that needs email to go at once should keep an Owner's computer open.

*Cloud backup in team mode* runs once per business: `auto_send` takes a database lock and reads the shared "last sent" time, as an Owner (`team_auth.background`). A folder target must exist on each Owner's computer that sends; storage in the cloud (S3) works from any of them, and the backup page says so.

*Secrets out of logs and backups.* `SharedSetting` is `Audited` with `secret` redacted and `status` left out; the Email page's own friendlier entry never had the password. The database change log (`dbaudit`, step 5) records column names only, never values, so it holds no secrets (a test checks the app's log; dbaudit has no value column). Backups leave out `core_sharedsetting` and `core_outgoingemail` (`DUMP_EXCLUDE`, and the before-update table copies too), as the files never were in backups; restoring keeps the settings in use.

*Leaving and joining.* Moving in leaves the files where they are; leaving team mode (`team.leave`) uses them again, while the team's settings stay in the team database for the others. A computer that joins uses the team's settings; its own files are unused until it leaves. Changing the settings on one computer changes them for the whole team.

*Tests.* `core/tests/test_shared_settings.py` (both stores, redaction, backups, the waiting emails, and on Postgres each role's reads and writes as its own login, and a Manager's email sent by the Owner's login); `test_team.py` checks moving in on Postgres.

**9. Invite a computer, remove a person.** *Depends on 6.*
- Owner's Users page: "Invite to this team" makes a one-time invite code holding host, database name and gate login (expires in 24 hours, single use). A new install's first-start screen gets "Join a team" → paste the code → sign in.
- Users page shows each person's database login state; switching someone off disables it immediately (and ends their open connections with `pg_terminate_backend`).

**Step 9 as built (2026-12-02).**

- `core.team_invites` and `core.models.TeamInvite` (migration `core/0012_team_invites`). A code is `ORVEL1-` + base64url(4-byte check + JSON of host, port, database, gate login and password, and a random secret). The database keeps only the secret's sha256 and an expiry 24 hours on. The check catches cut-short or mistyped codes before anything is sent.
- Using a code: the new install connects as the gate login and calls `orvel_gate.use_invite(hash, computer name)` (`SECURITY DEFINER`, granted only to the gate). It locks the row, refuses unknown, used and expired codes, marks it used, writes the app's audit entry (refused tries with a real code too: a reused code may have been passed on) and returns the business name. Only then is `team.json` written; after a restart people sign in. Creating and cancelling are audited through `Audited` (the hash is redacted).
- "Join a team" is on the first-start setup page (`/setup/`, desktop only) and the Team mode page. It isn't on the launcher's folder-choice window: that runs before Django and would need its own copy of the code.
- Users page (team mode): each person's login state from `pg_roles` (readable by every login, no admin needed): Active, Switched off, Needs a password reset (no login, e.g. after a restore), Still on (switched off in Orvel but not in the database: switch them off again). "Switch off now" on a person's page (`accounts.switch_off`) disables the login and ends its connections. On other computers the person's next page finds their login refused and signs them out (`team_views.login_refused`), rather than showing "Can't reach your database".
- **The gate login's password is not changed when an invite is used or a person is removed.** Every install's `team.json` holds it, so changing it would lock every other computer out until each is invited again: removing one person would stop the whole team. What it guards is small: the gate reads no tables, and only returns a person's login name and Argon2 salt (which prove nothing without their password; the database still checks each password) or uses an invite (which needs a 256-bit secret). A removed person keeps that much, as before. So single use and expiry govern joining through Orvel, not the secrecy of the gate. Changing it (e.g. after a laptop is stolen) stays possible by hand: an Owner runs "Set up team mode" again (`team_roles.install` makes a new gate password) and invites each computer again. Left for later: a button for that, and installs fetching the new gate password at a person's sign-in.
- Grants (step 7): `core_teaminvite` is declared for Owners only in `core/db_access.py`; the gate needs nothing more than EXECUTE on `use_invite`. Switching someone off leaves their role groups as they are: `NOLOGIN` is what stops them.

**10. Encrypted HR data.** *Depends on 6, 7.*
- Move People's private fields and documents into a separate table/app storage, encrypted with a business HR key (AES-GCM via `cryptography`). The key is wrapped once per person allowed to see private data, with a key derived from their password; granting or removing `people.manage_people` adds or removes their wrapped copy. The person's own record is readable through RLS plus a per-person wrap.
- Single-computer installs use the same tables (key wrapped for the same people), so there's one code path.

**Step 10 as built (2026-12-02).**

*What was built.*
- **Each person has a key pair** (`core.user_keys`, `core.UserKey` + `core.KeyWrap`, migration `core/0014_user_keys`): X25519, the private half locked with AES-GCM under an Argon2id key from their password (same settings as team logins), and for Owners also under their recovery key. It is opened at sign-in (before the two-step code, but usable only once fully signed in) and held in this process's memory for the session (a random token in the session finds it; never the key itself, never on disk). Restarting Orvel forgets it: on a single computer, where the session outlives a restart, people type their password once more on **Settings → Unlock** (`/settings/unlock/`), which pages link to when details are locked.
- **People's HR data** (`modules/people/hr.py`, migration `people/0003_encrypted_hr_data`): the private fields left the employee table for `PrivateRecord`. Details are encrypted under a per-record key; the record key is kept under the business **HR key** and sealed to the employee's own key pair; notes are under the HR key only (Managers, never the person). Document files are encrypted under the record key (`Document.sealed`). Every ciphertext names what and whose it is (AES-GCM associated data), so it can't be moved to another record. The HR key is never stored: `Seal` rows hold it sealed to the public key of every active Owner and `people.manage_people` holder; `HRKey` only says it exists.
- **Why key pairs, not one wrap per password**: the plan said "wrapped with a key derived from their password", which would mean nobody can share the key with a new Manager until that Manager types their password while someone who holds the key is also there. With public keys, whoever holds the HR key seals it to anyone allowed, signed in or not; a password still protects each person's private key.
- **Keeping seals in step** (`hr.sync`, answering the new `keys.sync` hook): it runs when someone signs in or unlocks, and right after an Owner adds someone, changes a role, switches someone off or resets a password (`core.accounts`), and when a record is linked to another account. With the HR key open it seals it to everyone newly allowed, seals record keys to their employees, and removes seals from people no longer allowed and from retired keys, never the last seal an allowed person's current key opens. Without the HR key open it does nothing; whoever holds it next does it.
- **First Owner sign-in**: the migration can't encrypt (the HR key needs a password), so it moves existing details into `PrivateRecord.waiting`/`waiting_notes`, readable exactly as before. The first Owner to sign in (or to save details, if People was switched on later) makes the HR key and encrypts everything waiting, documents included. Sample data waits the same way.
- **Database grants** (team mode): `core_userkey` public halves readable by everyone, rows written by their person or Owners; `core_keywrap` only the person's own (Owners write them for a reset). `people_privaterecord` and `people_seal` rows: the person's own or `manage_people`; `waiting_notes` is a column only `manage_people` may read; writing is `manage_people`'s. The old `people_private()` function is dropped. Since the details are encrypted, a login with SQL sees only ciphertext anyway.

*Passwords, resets and recovery (nothing is ever lost).*
- **Changing your own password** locks the same key under the new one (the change page opens it with the old password first if Orvel restarted).
- **A reset** (an Owner's temporary password, an emailed link, or a password changed outside Orvel, noticed at sign-in) can't open the old key, so it is **retired, never deleted**, and a new one made. If the Owner resetting holds the HR key, the seals move to the new key at once. Otherwise everything stays sealed to the retired key until either the person types their **old password on the Unlock page** (which opens the retired key and, if they hold the HR key, moves the seals themselves), or someone holding the HR key signs in (who re-seals the HR key and the person's record to their new key).
- **The Owner's recovery key** opens their key pair (current and retired), so recovering keeps everything: the key is locked under the new password and the new recovery key, and seals on retired keys move to it. Recovery keys made before this update (or before a reset) can't open the key: the Security page says so and asks for a new one. **The recovery story**: as long as one Owner or Manager who holds the HR key remembers their password, or one Owner has a current recovery key, nothing is lost. If every holder loses both, the private details and documents can't be opened by anyone (the price of not keeping the key anywhere); the work details, documents' titles and dates stay.
- **Losing access**: a demoted or switched-off person's seal is removed at the next sync. Removal stops future access in the app and (team mode) the database's row rules stop them reading records; it can't take back a copy of the HR key they may already have made. Rotating the HR key is left for later.

*Backups and exports.*
- **Backups** contain the encrypted data, the seals and the locked key pairs, never an open key. A restored backup opens with the passwords and recovery keys that were current when it was made.
- **Exports** ("Download all data", `core.backup.write_export`) contain **no private details at all**, neither encrypted nor decrypted: the encrypted columns are redacted from the audit log and so left out of the export, like passwords. A CSV export would put HR data in the clear in someone's Downloads folder, which is what this step prevents. The People staff CSV keeps work details only, as before. Left for later: an Owner-only decrypted HR export, if asked for.

*Where the design changed or is limited.*
- **Old audit entries** made before this update may hold private details in the clear (Employee changes were logged with values). The log is append-only, so they stay; new changes to private details are logged as "changed" without values.
- **Moving in to team mode** gives everyone but the Owner a temporary password; their old keys are retired at their first sign-in and re-sealed by the Owner (who holds the HR key) at the Owner's next sign-in.
- **Query budget**: the employee page reads the encrypted record and the sealed HR key: budget 17 (was 15).

**11. Documentation, website and release.**
- `help.html` team mode section, Neon setup guide, recommended IP allow-list, what the security model protects and what it doesn't (the "what's left" paragraph above, in plain words).
- Update `CLAUDE.md` commands and `BUSINESS_SUITE_PLAN.md`; release as 0.4.0.

## Left for later

- Hosted Orvel (paid) for businesses that don't want to set up a database.
- Phones and the PWA connecting to team mode.
- Working offline on a copy and syncing back.
