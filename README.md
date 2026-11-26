# Business Suite

Open-source tools to run a small business (CRM, orders, inventory, projects and more) in one installable app. Your data stays where you choose: your computer, your server, your cloud.

**Status:** Phase 0 (foundation). Sign-in, roles, audit log, business profile, contacts and the module system work; the CRM, Orders, Inventory and Projects modules are placeholders. See [`docs/BUSINESS_SUITE_PLAN.md`](docs/BUSINESS_SUITE_PLAN.md) and [`docs/PHASE0_TASKS.md`](docs/PHASE0_TASKS.md).

![The contacts list](docs/screenshots/contacts.jpg)

## Features

- **One app, switchable modules.** Turn on only what you use. A module can't be switched on before the modules it needs, or off while others depend on it. Switched-off modules disappear from the menu and their pages.
- **Contacts** shared by every module: people and companies, marked as customers, vendors or leads, with search as you type.
- **First-run setup.** A fresh install asks for your business name, currency, timezone and an Owner account, then you're in.
- **Roles.** Owner, Manager and Staff, plus per-module permissions. Owners decide who can see and change what.
- **Audit log.** Every create, change and delete, and every sign-in, is recorded with who, when and what changed. Entries can't be edited or removed. Owners and Managers can browse and filter it.
- **Secure by default.** Every page needs sign-in, passwords are hashed with Argon2, repeated wrong passwords lock the account for a while, and idle sessions expire.
- **Yours to run.** Works offline with no external services. SQLite by default, Postgres if you prefer. The database and secret key live in a data folder outside the code.
- **Not tied to a country.** The core has no country-, tax- or industry-specific rules; those will come as plugins.

| Switch modules on and off | Read the audit log |
|---|---|
| ![Module settings](docs/screenshots/modules.jpg) | ![Audit log](docs/screenshots/audit-log.jpg) |

## Development

Requires Python 3.12 (from python.org, your package manager, or `uv python install 3.12`). Postgres is optional.

On macOS and Linux, one command sets everything up and starts the app:

```bash
make dev
```

It creates `.venv`, installs `requirements/dev.txt`, installs the pre-commit hooks, runs migrations and starts the server at <http://127.0.0.1:8000/>. Use `make dev PORT=8001` if port 8000 is taken, and `make dev PYTHON=/path/to/python3.12` to pick the interpreter. On first run every page goes to the setup wizard, which asks for the business name, currency, timezone and your Owner account, then signs you in.

`make help` lists the other commands: `make test`, `make lint`, `make format` and `make check`.

**Windows** (until the Phase 1 desktop build), in PowerShell:

```powershell
py -3.12 -m venv .venv
.venv\Scripts\Activate.ps1
pip install -r requirements/dev.txt
pre-commit install
$env:SUITE_DEBUG = "1"
python manage.py migrate
python manage.py runserver
```

Usernames ignore case, and passwords are hashed with Argon2. Every page needs sign-in except the sign-in page, `/healthz` and (before setup only) `/setup/`. Five wrong passwords lock that username for 15 minutes from that address; `python manage.py axes_reset` unlocks everyone.

### Where data lives

The database and secret key live in a data folder outside the code, so updates never touch them:

| OS | Default data folder |
|---|---|
| macOS | `~/Library/Application Support/BusinessSuite` |
| Windows | `%LOCALAPPDATA%\BusinessSuite` |
| Linux | `~/.local/share/BusinessSuite` |

Set `SUITE_DATA_DIR` to use another folder, for example a Docker volume or a separate folder for development. The secret key is generated on first run and saved as `secret_key` in that folder, readable by your user only. Back up that folder, and keep it out of Dropbox, Google Drive and OneDrive while the app is running.

Test and lint:

```bash
make test
make lint
```

(Windows: `pytest`, then `ruff check . && ruff format --check .`.) Tests use an in-memory SQLite database. To run the same tests on Postgres, set `DATABASE_URL`, for example `DATABASE_URL=postgres://postgres:postgres@localhost:5432/suite make test`. CI runs `make lint`, `pip-audit`, and `make test` on both SQLite and Postgres 16.

## Settings

| Module | Used by | Database |
|---|---|---|
| `suite.settings.desktop` | `manage.py` (default) | SQLite in the data folder |
| `suite.settings.server` | `wsgi.py` / `asgi.py` | `DATABASE_URL` (Postgres or SQLite), else SQLite in the data folder |
| `suite.settings.test` | `pytest` | in-memory SQLite, or `DATABASE_URL` |

| Variable | Meaning |
|---|---|
| `SUITE_DATA_DIR` | Data folder (database, secret key); defaults to the OS user-data folder |
| `SUITE_SECRET_KEY` | Django secret key; overrides `<data folder>/secret_key` |
| `SUITE_DEBUG` | `1` turns on debug mode; off by default |
| `SUITE_SESSION_IDLE_MINUTES` | Sign out after this many idle minutes; default 120 |
| `DATABASE_URL` | Database connection string (server and test), e.g. `postgres://user:pass@host:5432/suite` |
| `SUITE_ALLOWED_HOSTS` | Comma-separated host names (server) |
| `SUITE_CSRF_TRUSTED_ORIGINS` | Comma-separated origins (server) |
| `SUITE_SECURE_COOKIES` | `0` allows cookies over plain HTTP (server); on by default |

## Contributing, security and licence

- [CONTRIBUTING.md](CONTRIBUTING.md): set-up, ground rules, style and how to sign off commits (DCO).
- [SECURITY.md](SECURITY.md): how to report a vulnerability privately.
- Business Suite is licensed under the [GNU Affero General Public License v3.0](LICENSE). If you run a modified version for others over a network, you must offer them its source code.
- Bundled front-end libraries keep their own licences; see [`static/vendor/README.md`](static/vendor/README.md).
