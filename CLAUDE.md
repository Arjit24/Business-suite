# CLAUDE.md

Guidance for Claude Code working in this repository.

## What this is
Business Suite: one installable, open-source Django application with switchable modules (CRM, Orders, Inventory, Projects, …) for small businesses. Users bring their own storage and compute. The full plan is in `docs/BUSINESS_SUITE_PLAN.md`; read it before starting any task.

## Current phase
**Phases 0–4 are built** (Inventory and Orders from Orvin, CRM, desktop app, Docker, backups, Projects with time tracking; the UI follows Orvin's look; see `docs/PHASE2_TASKS.md` and its "Left for later"). Next is Phase 5 (pick from "Next" in the plan); ask before starting it.

## Rules
- **Generic core.** No country-, tax- or industry-specific logic in `core/`, `contacts/` or `modules/`. That belongs in `plugins/` later.
- **Modules stay independent.** A module never imports another module's models. Use service functions or signals. Every module has a manifest (key, name, version, depends_on, menus, permissions).
- **Secure by default.** Every view requires login unless it's on the explicit public allow-list. Never commit secrets; read them from the environment or the data folder. Use Argon2 for passwords. Write an audit log entry on create/update/delete.
- **Works offline.** No CDN links. Vendor all static assets.
- **Data models:** UUID primary keys, `created_at`/`updated_at` on every model. Migrations must run on both SQLite and Postgres.
- **Small, reviewable steps.** One focused change per commit, with tests.

## Stack
Python 3.12, Django 5.2 LTS, server-rendered templates + HTMX, SQLite default / Postgres optional, pytest + pytest-django, ruff, pre-commit, GitHub Actions.

## Commands (fill in as they're created)
- Set up and run: `make dev` (creates `.venv`, installs, migrates, runs on :8000; `PORT=…`, `PYTHON=…` to override). Data goes to the OS user-data folder; set `SUITE_DATA_DIR` to use another. Windows: the manual commands in the README.
  (manual venv with a uv-managed Python: `"$(uv python find 3.12)" -m venv .venv`; uv's `python3.12` shim gives a broken venv)
- Test: `make test` (migration check + pytest; SQLite in memory; set `DATABASE_URL=postgres://…` to test on Postgres)
- Lint: `make lint` (`make format` to fix)
- Migrations check: `python manage.py makemigrations --check --dry-run --settings=suite.settings.test`
- Models: inherit `core.models.BaseModel`; `tests/test_model_rules.py` enforces UUID keys and timestamps. Users are `core.User` (`AUTH_USER_MODEL`).
- Roles: `core.roles` (`Role.OWNER/MANAGER/STAFF`, ranked). Protect views with `@role_required(Role.MANAGER)` or `RoleRequiredMixin`; assign with `assign_role(user, role)`.
- Audit log: put `core.models.Audited` first in a model's bases (`class Contact(Audited, BaseModel)`) and creates/updates/deletes are logged automatically; set `audit_exclude` / `audit_redact` for noisy or secret fields. For anything signals can't see (many-to-many edits, imports), call `core.audit.record(...)`. Entries are append-only.
- Business profile: `core.models.BusinessProfile.get()` returns the single row (created on first use); Owners edit it at `/settings/business/`, switch modules at `/settings/modules/`; Owners and Managers read the audit log at `/settings/audit/`. Reuse `core.models.AddressFields` (abstract) for any postal address, and `core.validators` for currency, country, timezone and locale codes.
- Modules: a module is an app with `module.py` defining `manifest = core.modules.ModuleManifest(...)` and (optionally) `urls.py`, mounted at `/<key>/` with namespace `<key>`. Add the app to `INSTALLED_APPS`. Modules are off until `core.modules.enable(key)` (refuses if a dependency is off; `disable` refuses if a dependent is on); URLs of switched-off modules return 404. Manifest permissions (`ModulePermission(codename, name, default_role)`) become `"<app_label>.<codename>"` after `migrate`; when first created they're granted to roles from `default_role` up. Check them in views with `@permission_required("app.codename", raise_exception=True)`. Manifest problems fail `manage.py check` (core.E010–E014).
- Inventory, Orders, CRM: other modules use `modules.<key>.services`, never their models. Orders works without Inventory (lines keep a product id + SKU; stock moves only when Inventory is on, via `inventory.services.issue_lines/receive_lines`, which lock rows and refuse shortages). CRM makes quotes via `orders.services.create_quote` only when Orders is on. Projects puts billable hours on a draft invoice via `orders.services.create_invoice` (only when Orders is on); invoiced time entries keep the invoice id and are locked. A running timer is a `TimeEntry` with `started_at` set (one per person, a partial unique constraint). Stock movements are append-only; quantities are `Decimal` with 3 places, money 2.
- Appointments: other modules use `modules.appointments.services`. Free times = `OpeningHours` (several per weekday) less `TimeOff` less active appointments (`busy_until` = end + the service's gap), up to `BookingSettings.capacity` at once; all in the business timezone (`services.business_tz()`; views wrap in `timezone.override`). The public booking page is `modules/appointments/public.py` (on `PUBLIC_URL_NAMES`, 404 unless the module and `BookingSettings.online` are on; honeypot + per-address limit; a booking is reached only by its secret `token`, redacted in the audit log). `book_online` locks the settings row and re-checks the time.
- People: other modules reach staff only through `modules.people.services` (`employees`, `get_employee`, `employee_for(user)`, `report_ids(user)`, `can_see_private`). An employee links to at most one `core.User`; private fields and documents are for `people.manage_people` or the person. Photo/PDF uploads are checked with `core.uploads.check_photo_or_pdf`.
- Imports: `core.imports` (`Column`, `run_import`, `import_page`) reads CSV/XLSX by header, checks all rows, saves all or nothing, audited. CSV downloads go through `core.exports` (formula-safe).
- Backup: `core.backup` (`write_backup`, `restore`, `auto_backup`, `snapshot_before_update`, `write_export`); Owners use `/settings/backup/`; `manage.py backup [--if-due|--before-update]`. Backups go to `SUITE_BACKUP_DIR` (data folder `backups/`).
- Desktop: `desktop/launcher.py` (first-start folder choice in `desktop/location.py`, one copy per data folder, backup before migrations, waitress on 127.0.0.1, pywebview window). Build: `pip install -r requirements/desktop.txt` then `.venv/bin/pyinstaller desktop/business_suite.spec --noconfirm`; smoke test with `"dist/Business Suite.app/Contents/MacOS/Business Suite" --no-window --port 8771`. CI: `.github/workflows/desktop.yml` (tags `v*` → draft release). Version: `suite.__version__` (keep `pyproject.toml` in step).
- Docker: `docker/Dockerfile`, `docker/compose.yml` (Postgres), `docker/README.md`.
- Contacts: other modules use `contacts.services` (`search_contacts`, `get_contact`, `create_contact`, `update_contact`, `delete_contact`, `customers`, `vendors`), never `contacts.models`. Tests for an app live in `<app>/tests/`; add new app folders to `testpaths` in `pyproject.toml`.
- Templates: extend `templates/base.html` (`{% block title %}`, `{% block content %}`); it gives the sidebar (`core.modules.menu_for`: each manifest `MenuItem` is a group with an `icon` and child pages), the top bar with the user menu, and flash messages. Sign-in style pages extend `core/auth_base.html`. A view can set `request.menu_path` to highlight a list for a detail page. All styling is `static/suite/suite.css` (no framework; Orvin's look: dark sidebar, blue accent, Sora/IBM Plex Sans); reuse its parts: `.page-head`, `article`/`.card` with `header`, `.stats`/`.stat`, `.flow`/`.flow-steps` (flow charts), `.bars`, `.columns-chart`, `.tabs`, `.empty`, `.badge-*`, `.table-wrap`. Template tags: `{% load suite_ui %}` → `{% icon "name" %}` (Lucide names in `static/vendor/make_icon_sprite.py`; add a name there and rebuild the sprite), `{% badge text %}`, `{% money value [currency] %}`, `|qty`, `|initials`, `|percent_of:total`. Manifests can add `dashboard_stats` (a template of `.stat` tiles), `dashboard_widget` and `quick_actions`. HTMX is loaded and sends the CSRF token. Never link to a CDN: put files in `static/vendor/` and record them in its README.
- Website: `website/` (download page; `website/build.py` → `website/_build/`, published by `.github/workflows/site.yml`). Screenshots in `website/img/` come from the running app with sample data.
- First run: until a named business and an active Owner exist, `core.setup.SetupRequiredMiddleware` sends every page to `/setup/` (which 404s afterwards). Test settings turn this off (`SUITE_REQUIRE_SETUP = False`); tests of setup itself use `override_settings(SUITE_REQUIRE_SETUP=True)` and call `core.setup.forget()`.
- Public views: mark with `@login_not_required` AND add the URL name to `PUBLIC_URL_NAMES` in base settings, or `manage.py check` fails (core.E002).
- Tests that sign in: use `client.force_login(user)`, or pass a request to `authenticate()` (django-axes requires it).
- Test settings use a fast MD5 hasher; wrap a test in `override_settings(PASSWORD_HASHERS=base.PASSWORD_HASHERS)` to exercise Argon2.
- Settings: `suite.settings.desktop` (default for manage.py), `server` (wsgi/asgi; `DATABASE_URL`, else SQLite in the data folder), `test` (pytest)

## Related code
`/Volumes/MyDrive/RetailManagement` (Orvin) is an older retail app that merges in during Phase 2. You may **read** it for reference (desktop launcher, tax engine, stock locations). **Never copy its settings files or anything with credentials**, and don't modify that repo.
