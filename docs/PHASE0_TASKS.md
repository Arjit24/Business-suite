# Phase 0 task list: foundation

Status: **approved 2026-11-22** with every recommendation below (D1–D6). D7 settled 2026-11-26: private repo `Arjit24/Business-suite` (working name; to be renamed). **All 15 steps are built** and pass locally on SQLite and Postgres 16; the last box to tick is a green CI run on PR #1. Source: `docs/BUSINESS_SUITE_PLAN.md` §8 (Phase 0) and §6 (security must-haves).

**Phase 0 is done when:** a fresh clone runs with one command, you can create a business and an admin, add contacts, and switch a stub module on and off, every action shows up in the audit log, and the tests pass in CI on SQLite and Postgres.

Rules for every step:
- One step is one commit, and it includes its tests. `pytest` and `ruff` pass before the commit.
- Every model uses `core.models.BaseModel`: a UUID primary key plus `created_at`/`updated_at`. Migrations run on both SQLite and Postgres.
- Every view requires login unless it's on the public allow-list. Creates, updates and deletes write an audit entry.
- No CDN links. Static assets are vendored into `static/vendor/`.
- I check in with you after each step.

---

## Steps

### 1. Repo scaffold
- Django 5.2 project `suite/` with `settings/{base,desktop,server,test}.py`. `manage.py` defaults to `suite.settings.desktop`.
- `requirements/base.txt` and `requirements/dev.txt`, pinned.
- `pyproject.toml` with the ruff and pytest config, plus `.pre-commit-config.yaml` (ruff lint and format, end-of-file and whitespace fixers).
- `.github/workflows/ci.yml`: a lint job, then a test matrix on SQLite and Postgres (a service container).
- `.gitignore` checked and `README.md` updated with the set-up, run and test commands. `CLAUDE.md` gets the same commands.
- **Tests:** a smoke test that each settings module imports, `manage.py check` passes, and `migrate` runs on an empty database.

### 2. Data folder, secrets and database config
- `suite/paths.py` uses `platformdirs` to find the data folder. `SUITE_DATA_DIR` overrides it. Data is never stored inside the install folder.
- The `SECRET_KEY` comes from the environment or from `<data>/secret_key`, generated on first run with `0600` permissions. `DEBUG` is off unless explicitly turned on.
- The SQLite database lives at `<data>/db.sqlite3`. Server settings read `DATABASE_URL` for Postgres, and fall back to SQLite in the data folder when it isn't set.
- The desktop settings allow `127.0.0.1` and `localhost` only.
- **Tests:** the key is created once and reused, the file permissions are correct, the env override wins, `DEBUG` defaults to off, and `DATABASE_URL` is parsed.

### 3. `core` app: base model and custom user
- `core.models.BaseModel` (abstract): UUID primary key, `created_at`, `updated_at`.
- `core.User` (`AUTH_USER_MODEL`): UUID primary key, username login with a case-insensitive unique username, optional email. This has to land before any app depends on `auth.User`.
- Argon2 is the first password hasher (`argon2-cffi`). Django's password validators are on.
- **Tests:** passwords are stored with Argon2, username uniqueness ignores case, and the primary key is a UUID.

### 4. Roles and permissions
- Owner, Manager and Staff are Django groups, created by a data migration.
- `core.roles`: `has_role(user, role)`, a `role_required` decorator and a mixin. Roles are ranked (Owner > Manager > Staff), each user has at most one, and superusers count as Owners. Per-module permissions come from the manifests in step 8.
- **Tests:** the migration creates the groups, and the role checks allow or block the right users.

### 5. Login-required middleware, login and logout
- Django 5.2's built-in `LoginRequiredMiddleware`: views opt out with `@login_not_required`, and a system check (`core.E002`) fails unless every opted-out URL is also on `settings.PUBLIC_URL_NAMES` (now `login`, `healthz`, `admin:login`; the setup wizard joins in step 11). Logout requires login and POST. Static files are served without login.
- Login and logout views with plain templates (styled in step 10). Session timeout after inactivity, which can be configured.
- **Tests:** every URL pattern not on the allow-list redirects anonymous users (one test walks the URL resolver), allow-listed URLs load, and sessions expire.
- Lockout (D4): `django-axes`, 5 failures per username + address, 15-minute cool-off, usernames counted case-insensitively. Unlock with `python manage.py axes_reset`.

### 6. Audit log
- `core.AuditEntry`: who (user ID + username snapshot, not a foreign key, so deleting a user never rewrites history), when, action (create/update/delete/login/logout/login_failed), object type, object id, an object label, the changed fields as JSON, and the IP address. Passwords are logged only as `***`; role changes are logged by `assign_role`.
- Append-only: saving an existing entry or deleting one raises an error, and the admin view is read-only.
- How entries get written: models opt in with an `Audited` mixin. `post_save`/`post_delete` signals record the changes, and middleware sets the current user in a `contextvar`. Login signals record auth events.
- **Tests:** create, update and delete each produce one entry with the right changes; editing or deleting an entry fails; the actor is recorded inside a request and is `None` outside one (for example in management commands).

### 7. Business profile
- `core.BusinessProfile` (a single row): name, legal name, a generic address, email, phone, currency code (ISO 4217), timezone and locale. Nothing specific to a country. It is audited.
- An Owner-only edit view.
- **Tests:** only one row can exist, only Owners can edit it, and edits are audited.

### 8. Module registry
- `core.modules`: a `ModuleManifest` dataclass with key, name, version, `depends_on`, menus, permissions and `dashboard_widget`. Each module provides it in `module.py`, which is found by scanning the installed apps.
- `core.ModuleState` stores whether each module is on or off. A service has `enable(key)` and `disable(key)`: a module can't be switched on before its dependencies, and can't be switched off while modules that depend on it are on. Both are audited.
- A guard returns 404 for any URL of a module that is switched off.
- A system check flags manifest problems: unknown dependencies, circular dependencies and duplicate keys.
- Stub modules `modules/{crm,orders,inventory,projects}`: a manifest and one placeholder page each, with no models. `orders` depends on `contacts`.
- **Tests:** dependency rules both ways, a cycle is caught by the check, switched-off module URLs return 404, and the permissions from the manifests are created.

### 9. Contacts
- `contacts.Contact`: kind (person or company); name; email, phone and a generic address; a `company` foreign key to another contact, for people who work at a company; flags `is_customer`, `is_vendor` and `is_lead`; notes. It is audited and has its own manifest. Other modules use it through `contacts.services`, never by importing its models.
- List (HTMX search and type filter), detail, create, edit and delete views, permission-checked.
- **Tests:** model rules (a company can't belong to another company), the service functions, the views (permissions, search) and audit entries.

### 10. Base layout and navigation
- Vendor HTMX and the CSS kit (decision D2) into `static/vendor/`, noting their versions and licences in `static/vendor/README.md`.
- `templates/base.html`: header with the business name, a menu built from the enabled modules that the user has permission to see, user menu and flash messages. The login and contacts pages are restyled to use it.
- **Tests:** the menu shows only enabled modules the user has permission for, and a test fails if any template or static file references an `http(s)://` asset.

### 11. First-run setup wizard
- While no business profile or Owner exists, every request goes to `/setup/`. The wizard takes the business name, currency, timezone and the Owner account, and then signs the Owner in.
- Once setup is complete, `/setup/` returns 404 and is taken off the public list.
- **Tests:** the redirect happens before setup, completing it creates the profile, the Owner and audit entries, and it can't be run again.

### 12. Module settings and audit log pages
- An Owner-only page to switch modules on and off, with the dependency errors shown on the page.
- An audit log viewer for Owners and Managers, with paging and filters by user, object type and date. It is read-only.
- **Tests:** permissions, toggling through the UI, and the filters.

### 13. One-command run
- `make dev`: creates `.venv`, installs `requirements/dev.txt`, runs migrations and starts the dev server. `make test` and `make lint` as well.
- Windows developers use the commands in the README until the Phase 1 desktop build.
- **Tests:** CI runs `make test` and `make lint`, so the Makefile is exercised.

### 14. Project docs
- `LICENSE` (decision D1), `CONTRIBUTING.md` (setup, style, commit rules, sign-off per D5), `SECURITY.md` (how to report a vulnerability) and a README with a feature list and screenshots.
- **Tests:** none beyond CI. This step has no code.

### 15. Phase 0 acceptance test
- One end-to-end test that follows the "done when" line: fresh database, then setup wizard, then sign in, add a contact, switch a stub module on and off, and check that the audit log has every action.
- Confirm CI is green on SQLite and Postgres, then tick off Phase 0 in the plan.

---

## Decisions I need from you

| # | Decision | My recommendation | Why |
|---|---|---|---|
| D1 | **Licence** | **AGPL-3.0** | It keeps hosted forks open, which suits a self-hosted app. Pick Apache-2.0 instead if you want companies to embed the suite in their own products. |
| D2 | **UI kit** | **Pico CSS v2** (one vendored file) + a small `suite.css` | No build step, so it works offline and with PyInstaller as is. It styles plain semantic HTML, so templates stay simple and switching later is cheap. Bootstrap is the fallback if you want ready-made dropdowns and modals. Tailwind adds a build step, which I'd avoid. |
| D3 | **Login with username or email** | **Username, email optional** | Your pilot is a family business, and counter staff may not have their own email address. |
| D4 | **Lockout after failed logins in Phase 0?** | **Yes**, via `django-axes`, inside step 5 | It's on the plan's "before any pilot user" list and costs little to add now. |
| D5 | **Contributor sign-off** | **DCO** (`Signed-off-by` on each commit) | It's light for contributors. If Orvin might become a paid product built on the suite (plan §11.1), you would also need a CLA or to keep copyright of the code. Decide that before outside contributions arrive. |
| D6 | **Dependency scanning in CI now** | **Yes**, add `pip-audit` to CI in step 1 | It's one job, and catching vulnerable packages early is cheaper. |
| D7 | **GitHub repository** | Create it before step 1 is pushed | **Decided:** private repo `Arjit24/Business-suite` for now; a better name comes later. |

## Choices I'm making unless you object
- Postgres config comes from `DATABASE_URL` (`dj-database-url`). CI tests Postgres 16.
- Roles are Django groups, not a separate role model.
- The audit log uses opt-in signals plus a `contextvar` for the current user, not a third-party audit package.
- Contact types are three boolean flags, not a many-to-many table, which keeps queries and migrations simple on both databases.
- The stub modules are page-only shells. No module models until their own phase.
- Not needed for Phase 0: the product name and domain, hub-mode HTTPS, and everything in Phase 1 (desktop build, Docker, backups).
