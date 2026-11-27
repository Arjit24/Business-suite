# Contributing to Business Suite

Thanks for helping. This project is early (Phase 0: foundation), so the most useful contributions right now are bug reports, small fixes and feedback on the plan in [`docs/BUSINESS_SUITE_PLAN.md`](docs/BUSINESS_SUITE_PLAN.md).

## Set up

You need Python 3.12 and `make` (macOS or Linux). On Windows, use the PowerShell commands in the [README](README.md#development).

```bash
make dev      # .venv, dependencies, pre-commit hooks, migrations, dev server on :8000
make test     # migration check + the test suite (SQLite in memory)
make lint     # ruff lint and format check
make format   # fix what ruff can fix
```

To run the tests on Postgres too, start one (for example `docker run --rm -e POSTGRES_PASSWORD=postgres -e POSTGRES_DB=suite -p 5432:5432 postgres:16`) and run `DATABASE_URL=postgres://postgres:postgres@localhost:5432/suite make test`. CI runs both.

## Ground rules

These keep the suite safe, generic and easy to review. Pull requests that break them will be asked to change.

- **Generic core.** No country-, tax- or industry-specific logic in `core/`, `contacts/` or `modules/`. That belongs in `plugins/` (later).
- **Modules stay independent.** A module never imports another module's models. Use service functions (like `contacts.services`) or signals. Every module has a `module.py` manifest.
- **Secure by default.** Every view needs sign-in unless it is on the public allow-list (`PUBLIC_URL_NAMES`, enforced by `manage.py check`). Check roles or permissions in every view. Never commit secrets.
- **Audited.** Models people edit include the `Audited` mixin, so creates, changes and deletes are logged.
- **Works offline.** No CDN links; vendor front-end files into `static/vendor/` and record them in its README. A test enforces this.
- **Data models.** UUID primary keys and `created_at`/`updated_at` (inherit `core.models.BaseModel`). Migrations must run on SQLite and Postgres.

[`CLAUDE.md`](CLAUDE.md) lists the conventions in more detail (roles, audit log, modules, templates, tests).

## Style

- Python is formatted and linted by ruff (`make format`, `make lint`); pre-commit runs them on every commit.
- Templates extend `templates/base.html` and use plain semantic HTML styled by Pico CSS. Keep custom CSS in `static/suite/suite.css` small.
- Write user-facing text in plain, short sentences. Say what happened and what to do next.

## Commits and pull requests

- **One focused change per commit, with tests.** A reviewer should be able to read the diff in one sitting.
- Write the subject in the imperative ("Add contact search", not "Added…"), under about 70 characters, and explain *why* in the body.
- Every pull request must pass CI (lint, dependency audit, tests on SQLite and Postgres).

### Sign your commits (DCO)

We use the [Developer Certificate of Origin](https://developercertificate.org/) instead of a contributor licence agreement. By adding a `Signed-off-by` line you certify that you wrote the change or otherwise have the right to submit it under the project's licence (AGPL-3.0).

```bash
git commit -s -m "Add contact search"
```

This adds `Signed-off-by: Your Name <you@example.com>` using your git name and email. Forgot? `git commit --amend -s` for the last commit, or `git rebase --signoff main` for a branch.

## Reporting security problems

Please don't open a public issue. See [SECURITY.md](SECURITY.md).

## Licence

By contributing, you agree that your contributions are licensed under the [GNU Affero General Public License v3.0](LICENSE).
