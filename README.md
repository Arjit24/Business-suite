# Business Suite

Open-source tools to run a small business (CRM, orders, inventory, projects and more) in one installable app. Your data stays where you choose: your computer, your server, your cloud.

**Status:** Phase 0 (foundation). See [`docs/BUSINESS_SUITE_PLAN.md`](docs/BUSINESS_SUITE_PLAN.md) and the step list in [`docs/PHASE0_TASKS.md`](docs/PHASE0_TASKS.md).

## Development

Requires Python 3.12. Postgres is optional.

```bash
python3.12 -m venv .venv
source .venv/bin/activate
pip install -r requirements/dev.txt
pre-commit install
```

Run the app locally:

```bash
export SUITE_SECRET_KEY=dev-only SUITE_DEBUG=1
python manage.py migrate
python manage.py runserver
```

Then open <http://127.0.0.1:8000/healthz>. A one-command `make dev` arrives in a later Phase 0 step, and `SUITE_SECRET_KEY` will be generated automatically.

Test and lint:

```bash
pytest
ruff check . && ruff format --check .
```

`pytest` uses an in-memory SQLite database. To run the same tests on Postgres, set `DATABASE_URL`, for example `DATABASE_URL=postgres://postgres:postgres@localhost:5432/suite pytest`. CI runs lint, `pip-audit`, and the tests on both SQLite and Postgres 16.

## Settings

| Module | Used by | Database |
|---|---|---|
| `suite.settings.desktop` | `manage.py` (default) | SQLite |
| `suite.settings.server` | `wsgi.py` / `asgi.py` | `DATABASE_URL` (SQLite or Postgres) |
| `suite.settings.test` | `pytest` | in-memory SQLite, or `DATABASE_URL` |

| Variable | Meaning |
|---|---|
| `SUITE_SECRET_KEY` | Django secret key (required for now) |
| `SUITE_DEBUG` | `1` turns on debug mode; off by default |
| `DATABASE_URL` | Database connection string (server and test) |
| `SUITE_ALLOWED_HOSTS` | Comma-separated host names (server) |
| `SUITE_CSRF_TRUSTED_ORIGINS` | Comma-separated origins (server) |
| `SUITE_SECURE_COOKIES` | `0` allows cookies over plain HTTP (server); on by default |
