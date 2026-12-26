# Orvel

Open-source tools to run a small business (CRM, orders, inventory, projects and more) in one installable app. Your data stays where you choose: your computer, your server, your cloud.

**Status:** 0.5.0: Contacts, CRM, Orders, Inventory, Projects, Expenses, Appointments, People, Leave and Reports work, plus email and recurring invoices, plugins (the first: India GST), two-step sign-in, encrypted cloud backups, team mode (several computers sharing one business through its own Postgres database), and Orvel accounts (a business number and a number for each person, no personal data on our server) for new businesses. A dashboard in sections with a sales funnel, a dark theme, and the business's own logo on its invoices. Runs as a desktop app (macOS, Windows), on a server with Docker, or from source. See [`docs/BUSINESS_SUITE_PLAN.md`](docs/BUSINESS_SUITE_PLAN.md).

![The dashboard](website/img/dashboard.jpg)

## Features

- **One app, switchable modules.** Turn on only what you use. A module can't be switched on before the modules it needs, or off while others depend on it. Switched-off modules disappear from the menu and their pages.
- **Contacts** shared by every module: people and companies, marked as customers, vendors or leads, with search as you type and import from CSV or Excel.
- **Inventory.** Products (SKU, prices, units, pictures, reorder level), stock at several locations, every change kept in the stock history, stock counts and moves, low-stock alerts, import of products and opening stock.
- **Orders.** Quotes, sales orders, invoices, credit notes, purchase orders and bills, numbered your way. Search or scan products, with a tax for each line and totals as you type. A quote becomes an order, then an invoice, in one click; a purchase order is received, and billed, in parts. Credit all or part of an invoice, with refunds and returned goods. Stock goes out once, when you fulfil or invoice, and comes in when goods arrive. Payments, what's owed and overdue, and printable PDFs (with ₹ and the main Indian scripts).
- **Email.** Send quotes and invoices as PDFs from your own email address (your mail provider's SMTP). Optional reminders to customers about overdue invoices every few days, and a morning email to each person with their CRM follow-ups.
- **Recurring invoices.** Repeat an invoice every week, month, quarter or year (rent, retainers, subscriptions): each copy is kept as a draft, issued, or issued and emailed.
- **Reports.** Sales, purchases, expenses, stock value and hours for any period, top customers and best-selling items, and an estimated profit after the cost of the goods sold, each downloadable as CSV.
- **CRM.** Leads, a pipeline board of deals, calls, meetings, notes and follow-ups with due dates. A won deal makes the contact a customer and can become a quote.
- **Projects.** Projects for customers with a task board, deadlines, hour budgets, a timer and weekly timesheets. Billable hours go on a draft invoice in one click (when Orders is on).
- **Appointments.** Services with their length and price, opening hours with breaks and days off, and a week calendar. An optional booking page lets customers pick a free time without an account; you confirm requests (or let them confirm themselves), and customers can cancel with the link they get. An appointment goes on an invoice in one click (when Orders is on).
- **People.** A staff directory with job titles, departments and who reports to whom. Private details (personal contacts, birthday, address, emergency contact) and documents such as contracts and IDs are seen only by Managers and the person themselves; documents that run out are flagged. Private details and documents are encrypted with keys locked under the passwords of the people allowed to see them.
- **Leave.** Kinds of leave with days a year, requests approved by a Manager or the person's own manager, days left per person each year (with carried-over days), public holidays and your working days, and a "who's off" view that never shows anyone else why.
- **A dashboard that shows the flow.** What's owed and overdue, invoiced per month, top customers, the pipeline, low stock, your tasks and hours, and a chart of how a sale moves from quote to paid. Every document shows where it is in that flow.
- **Backup and export.** Download a backup any time and restore it here or on a new install. The desktop app also keeps a daily backup and one before every update. Export everything as spreadsheets.
- **First-run setup.** A fresh install asks for your business name, currency, timezone and an Owner account, then you're in. An online Orvel account is optional.
- **Update notice.** The desktop app checks once a day for a newer version and tells you where to download it. You can switch this off.
- **Roles.** Owner, Manager and Staff, plus per-module permissions. Owners decide who can see and change what.
- **Audit log.** Every create, change and delete, every sign-in, import, backup and restore is recorded with who, when and what changed. Entries can't be edited or removed.
- **Team mode.** Several computers share one business through a Postgres database the business owns (a free Neon project is enough to start). Each person signs in to the database with their own login, made from their Orvel password and never saved on any computer, so the database itself allows each person only what Orvel allows them. Database rules guard invoices, stock and payments, and the database keeps a change log nobody can edit. The Owner invites a computer with a one-time code and switches someone off in one click. See [`docs/PHASE7_TEAM_MODE.md`](docs/PHASE7_TEAM_MODE.md).
- **Secure by default.** Every page needs sign-in (except the booking page, if you switch it on), passwords are hashed with Argon2, repeated wrong passwords lock the account for a while, and idle sessions expire.
- **Yours to run.** Works offline with no external services. SQLite by default, Postgres if you prefer. The database and secret key live in a data folder outside the code.
- **Not tied to a country.** The core has no country-, tax- or industry-specific rules; those will come as plugins.

| An invoice and where it is in the flow | A project with its tasks and hours |
|---|---|
| ![An invoice](website/img/invoice.jpg) | ![A project](website/img/project.jpg) |

## Download

The desktop apps are built by CI ([`.github/workflows/desktop.yml`](.github/workflows/desktop.yml)) for macOS (Apple silicon and Intel) and Windows. Each run keeps them as downloadable artifacts; pushing a version tag such as `v0.2.0` attaches them to a draft release under **Releases**.

- **macOS:** open the `.dmg` and drag *Orvel* to Applications. The app isn't signed by Apple yet, so the first time, Control-click it and choose **Open** (on macOS 15, open it once, then allow it under *System Settings → Privacy & Security*).
- **Windows:** run `Orvel-Setup-….exe`. No administrator password is needed. Windows SmartScreen may warn that the app is unrecognised: choose **More info → Run anyway**. The `-portable.zip` runs without installing.

On first start the app asks where to keep your data. It opens in its own window and works offline. To build it yourself: `pip install -r requirements/desktop.txt`, then `pyinstaller desktop/business_suite.spec` (see [`desktop/`](desktop/)).

**Servers, NAS and VPS:** run it with Docker and Postgres; see [`docker/README.md`](docker/README.md).

**Download page:** [`website/`](website/) is the public landing page (features, a flow chart, screenshots and the download buttons). `.venv/bin/python website/build.py` writes it to `website/_build/`; the *Website* workflow publishes it with GitHub Pages once Pages is turned on (*Settings → Pages → Source: GitHub Actions*). For now it runs only when started by hand (*Actions → Website → Run workflow*); the comment at the top of `.github/workflows/site.yml` says how to make it publish on every change. The download buttons point at the release for the current version, so publish that release first. While the repository is private, visitors can't download the files.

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

The database and secret key live in a data folder outside the code, so updates never touch them. (The folder keeps the app's old name, Business Suite.)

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
- Orvel is licensed under the [GNU Affero General Public License v3.0](LICENSE). If you run a modified version for others over a network, you must offer them its source code.
- Bundled front-end libraries keep their own licences; see [`static/vendor/README.md`](static/vendor/README.md).
