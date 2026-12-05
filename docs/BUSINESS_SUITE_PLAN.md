# Business Suite: open-source tools to run a small business

Working name: **Business Suite** (rename later).
Written 2026-11-21. Effort figures are rough estimates for one developer.

---

## 1. The idea in one screen

| Question | Answer |
|---|---|
| What is it? | A family of generic, open-source business tools (CRM, orders, inventory, projects, …) that any small business can use. |
| Who is it for? | Small businesses (1–20 people) of any kind, and anyone who wants to own their data. |
| Why build it? | To keep building creatively, help real people, and show end-to-end engineering in a portfolio. Not to compete with anyone. |
| How is it shipped? | **One installable suite** with modules you switch on or off. Desktop app (Windows, macOS, Linux), Docker for servers/NAS, PWA for phones. |
| Where does data live? | Wherever the owner chooses: their computer, their own server/database, and encrypted backups in their own cloud storage. Never on our servers. |
| What do we host? | Only a public demo with fake data that resets nightly, the docs, and the downloads. |
| Relationship to Orvin | Fresh codebase. Orvin (RetailManagement) is merged in later as the Orders + Inventory module. See section 11. |

---

## 2. Principles

1. **Generic core.** Core modules know nothing about countries or industries. Local rules (tax, accounting exports, invoice templates, number formats) are plugins.
2. **Each module works alone, and they connect when installed together.** Shared contacts; a won deal becomes a quote, logged hours become an invoice, low stock creates a purchase order.
3. **The owner's data stays with the owner.** They choose the location, can export everything anytime, and nothing is sent to us. No telemetry.
4. **Installation takes one step.** If it needs a terminal, it isn't finished (Docker excepted, for technical users).
5. **Secure by default.** No default passwords, every view requires login unless explicitly public, secrets never in the repo.
6. **One module at a time, finished properly.** A module is done when it's tested, documented, installable and used by a pilot user.
7. **Pilot users test it, but they don't decide what goes in.** Feedback shapes priorities, not the generic design.

---

## 3. Tool list

Effort: **S** = weeks, **M** = 1–2 months, **L** = several months.

### Platform (everything depends on it)

| Tool | What it does | Effort | Verdict |
|---|---|---|---|
| Core | Business profile, users, roles, contacts, settings, audit log, activity timeline | M | **Core**: build it first |
| Installer + backup | Desktop installer, Docker image, encrypted backups, tested restore | M | **Core**: this is what makes the project different |
| Import/export | Excel/CSV in, CSV/JSON out, full data export | S | **Core** |
| Notifications | In-app and email reminders | S | **Core** |
| Module registry | Turn modules on/off, menus, permissions | S | **Core** |
| Plugin system | Tax packs, export formats, custom fields | M | **Next** (after two modules exist) |
| API | REST API (Django REST Framework) | S–M | **Later** |

### Sales and customers

| Tool | What it does | Effort | Verdict |
|---|---|---|---|
| CRM | Leads, deals pipeline, activities, follow-ups | M | **Core** |
| Order Management | Quote → order → invoice → payment; purchase orders | M | **Core** (Orvin merges here) |
| Recurring billing | Repeat invoices, subscriptions | S | **Next**: a feature of Orders |
| POS | Counter checkout, works offline | M–L | **Later** |
| Online store | Storefront, payments | L | **Skip** (good options exist; payment risk) |
| Email marketing | Campaigns | M | **Skip** (deliverability is a job in itself) |

### Operations

| Tool | What it does | Effort | Verdict |
|---|---|---|---|
| Inventory | Products, stock, locations, movements, reorder alerts | M | **Core** (Orvin merges here) |
| Purchasing | Vendor POs, receiving | S | **Core**: part of Inventory/Orders |
| Project Management | Projects, tasks, kanban, due dates | M | **Core** |
| Time tracking | Timers, timesheets, billable hours | S | **Next**: a feature of Projects |
| Asset tracking | Equipment, assignments, maintenance | S | **Later** |
| Manufacturing | Bill of materials, production orders | L | **Later** |

### Money

| Tool | What it does | Effort | Verdict |
|---|---|---|---|
| Expenses | Receipts, approvals, categories | S | **Next** |
| Light accounting | Ledger, P&L, balance sheet | L | **Later**; exports to existing accounting software come first |
| Payroll | Salaries, payslips | L | **Skip** (country-specific, legal risk) |

### People

| Tool | What it does | Effort | Verdict |
|---|---|---|---|
| Employee directory | Staff records, documents | S | **Built** (Phase 5, People) |
| Leave and attendance | Requests, approvals, balances | S–M | **Leave built** (Phase 5); attendance later |
| Shift scheduling | Rosters | M | **Later** |
| Recruiting | Applicants, stages | M | **Skip for now** |

### Customer service

| Tool | What it does | Effort | Verdict |
|---|---|---|---|
| Appointments | Public booking page, availability | M | **Built** (Phase 5) |
| Helpdesk | Tickets from email or a form | M | **Later** |
| Forms and surveys | Forms that feed CRM or tickets | S | **Later** |

### Insight and collaboration

| Tool | What it does | Effort | Verdict |
|---|---|---|---|
| Dashboards/reports | Cross-module summaries | S–M | **Next** |
| Ask your data (AI) | Natural-language questions; bring your own API key or local model (Ollama) | M | **Later** |
| Docs/wiki, team chat, file storage | — | — | **Skip** (good open-source options exist) |
| Contracts/e-sign | — | M | **Skip** (legal complexity) |

---

## 4. Platform decisions

### One suite, modules toggled
Ship one application. Every module is a Django app that is always installed in code but **enabled per business** through the module registry. Someone who only wants Inventory turns on only Inventory. This gives one installer, one update path, one backup system, and shared data without syncing between apps.

### Where it runs

| Platform | How |
|---|---|
| Windows, macOS, Linux desktop | Python + Django + SQLite bundled with PyInstaller; native window with pywebview; served locally by waitress on `127.0.0.1` |
| Server, NAS, VPS, Raspberry Pi | Docker image + `docker-compose.yml`; SQLite or Postgres |
| Phones and tablets | PWA that connects to a desktop "hub" or server install. Phones are clients, not hosts. |

### Modes
- **Single computer:** desktop app, data in the OS user-data folder (`platformdirs`), never inside the install folder.
- **Small team (hub mode):** one install serves the LAN; others use a browser or the PWA. Opt-in setting; binds to the LAN only when enabled, with HTTPS.

### Updates
The app checks for a new release, **backs up automatically**, then runs migrations. If migrations fail, the backup is restored.

### Code signing
macOS notarization (Apple Developer account, ~$99/year), Windows signing (look at free signing programs for open-source projects, e.g. SignPath Foundation). Linux: AppImage/Flatpak.

---

## 5. Bring-your-own storage

| Data | Options | Implementation |
|---|---|---|
| Live database (desktop) | Local SQLite | Default |
| Live database (server) | SQLite or the owner's Postgres (Supabase, Neon, RDS, own server) | Connection string in setup |
| Attachments | Local disk or any S3-compatible bucket (S3, Backblaze B2, Cloudflare R2, Wasabi, MinIO) | `django-storages` |
| Backups | S3-compatible, Google Drive, Dropbox, OneDrive, SFTP, NAS | Bundled **rclone** |
| Continuous DB backup | S3-compatible bucket | **Litestream** (SQLite replication) |

**Rule:** never put a live SQLite database inside a Google Drive/Dropbox/OneDrive synced folder. Those tools can corrupt a file that's being written to. Live data stays local, and only backups go to synced folders.

### Setup wizard
> Where should your data live?
> 1. This computer only
> 2. This computer + automatic encrypted backups to my cloud *(recommended)*
> 3. My own server/database *(teams)*

---

## 6. Security scope

### Must have before any pilot user
- Argon2 password hashing, lockout after repeated failed logins, session timeouts
- Roles: Owner, Manager, Staff (plus per-module permissions)
- Login required on every view by default (middleware), with an explicit allow-list for public pages
- Append-only audit log: who created, changed or deleted what, and when
- Secret key generated on first run and stored in the data folder; no secrets in the repo; `DEBUG` off in builds
- Desktop binds to `127.0.0.1` only
- Automatic daily versioned backups with a **tested restore**
- No CDN dependencies (everything vendored, so it works offline and leaks nothing)

### Soon after
- Encrypted backups (owner passphrase) + **recovery key** shown/printed at setup
- TOTP two-factor login
- HTTPS for hub/server mode (Caddy for Docker)
- Cloud credentials in the OS keychain (`keyring`)
- Dependency scanning in CI (pip-audit, Dependabot), signed releases, SBOM

### Later
- SQLCipher database encryption for the desktop build
- `SECURITY.md` (vulnerability reporting) and a written threat model
- Data deletion tooling

---

## 7. Architecture

```
business-suite/
├── suite/                # Django project: settings/{base,desktop,server,test}.py, urls, wsgi
├── core/                 # business profile, users, roles, settings, audit log, module registry
├── contacts/             # shared people/companies (customers, vendors, leads)
├── modules/
│   ├── crm/
│   ├── orders/           # quotes, orders, invoices, payments, purchase orders
│   ├── inventory/        # products, stock, locations, movements
│   └── projects/         # projects, tasks, time
├── storage/              # storage + backup adapters (local, S3, rclone, litestream)
├── plugins/              # later: tax packs, export formats
├── desktop/              # launcher, PyInstaller spec, icons, installers
├── docker/               # Dockerfile, compose files, Caddyfile
├── templates/ static/    # shared UI (vendored assets only)
└── docs/
```

### Module contract
Each module provides a manifest (e.g. `module.py`) declaring: key, name, version, dependencies (e.g. `orders` needs `contacts`), menu entries, permissions and a dashboard widget. Core reads the manifests, shows enabled modules only, and blocks a module from being enabled unless its dependencies are enabled too.

Modules talk to each other through **service functions and Django signals**, not by importing each other's models directly, so each one stays independent.

### Stack
- Python 3.12, Django 5.2 LTS
- Server-rendered templates + **HTMX** + a small vendored CSS framework; no SPA
- SQLite default, Postgres optional; tests run on both
- pytest + pytest-django, ruff, pre-commit, GitHub Actions (tests, lint, pip-audit, builds per OS)
- UUID primary keys and `created_at`/`updated_at` on every table (helps future sync and merge)

---

## 8. Phases

### Phase 0: foundation (2–3 weeks)
- Repo scaffold, settings split, tooling (ruff, pytest, pre-commit, CI)
- `core`: users, roles, login-required middleware, audit log, business profile, module registry
- `contacts`: one model for people and companies with types (customer, vendor, lead)
- Base layout, navigation driven by enabled modules, first-run setup wizard (business name, admin user)
- Docs: README, CONTRIBUTING, SECURITY, LICENSE

**Done when:** a fresh clone runs with one command, you can create a business and admin, add contacts, toggle a stub module, and every action shows up in the audit log, with tests passing in CI.

**Status (2026-11-26): done.** Every item above is built and `tests/test_acceptance.py` checks the "done when" line end to end. CI (lint, pip-audit, tests on SQLite and Postgres 16) is green on PR #1 in `Arjit24/Business-suite` (a working name).

### Phase 1: installable + safe (2–3 weeks)
**Status (2026-11-26): built**, apart from rclone backup targets and code signing. Desktop launcher and PyInstaller builds for macOS and Windows in CI, Docker image and compose file, backup and restore (also before updates and daily), export everything, and the data-location choice on first start. Details in `docs/PHASE2_TASKS.md`.

- Desktop launcher (pywebview + waitress), PyInstaller builds for macOS and Windows in CI
- Docker image + compose
- Backup/restore (local first, then rclone targets), backup before update, export everything
- Data-location step in the setup wizard

### Phase 2: Orders + Inventory (4–6 weeks)
**Status (2026-11-26): built**, from Orvin's models and logic (mapping in `docs/PHASE2_TASKS.md`).

- Built generically, **merging Orvin's models and logic** (see section 11)
- Products, stock locations, movements; quotes → orders → invoices → payments; purchase orders
- PDF documents, numbering rules, generic tax lines
- CSV/Excel import for products, contacts, opening stock

### Phase 3: CRM (3–4 weeks)
**Status (2026-11-26): built.**

- Leads, pipeline (kanban), activities, reminders; won deal → quote

### Phase 4: Projects (3–4 weeks)
- Projects, tasks, kanban/list, time tracking; billable time → invoice

**Status (2026-11-27): built.** Projects with customer, status, deadline, hourly rate and hour budget; tasks on a board (to do, in progress, waiting, done) and a "My tasks" list; a timer and a weekly timesheet; billable hours to a draft Orders invoice. The whole app was also restyled after Orvin's look, with a download website in `website/`.

### Phase 5: plugins, Expenses, Appointments, People, Leave, security

**Status (2026-11-27): built**, released as 0.2.0: the plugin system with India GST, Expenses, Appointments with a public booking page, People, Leave, two-step sign-in, encrypted cloud backups, and PDFs with ₹ and Indian scripts.

### Phase 6: Reports, email, recurring invoices

**Status (2026-11-28): built.** Reports for any period (sales, purchases, expenses, stock value, hours, estimated profit, CSV); email through the business's own SMTP (send quotes and invoices, overdue reminders, follow-up emails); recurring invoices; daily jobs (`manage.py daily`).

### Phase 7: Team mode (bring your own database)

**Status (2026-12-03): built**, released as 0.3.0 with the rename to Orvel (`docs/PHASE7_TEAM_MODE.md`): every install of a team connects to one Postgres database the business owns (Neon free plan to start), with a Postgres login per person and permissions enforced by the database; database rules and a change log; uploads and shared settings in the database; invites; HR details and documents encrypted with keys only the people allowed to see them can open.

### Phase 8: Orvel accounts

**Status (2026-12-04): planned** (`docs/PHASE8_ACCOUNTS.md`). Every install belongs to an Orvel account checked by our own accounts server: one random business number per business and one member number per person, Mullvad-style, with no names or emails on the server. People sign in locally as today; the app checks back every few hours, warns after 2 days offline and turns read-only after 14.

### Next: pick from "Next"
Plugin system (first: CSV export, India GST/Tally pack), Expenses, Appointments, Dashboards, Employee directory, Leave, PWA, encrypted cloud backups, 2FA.

---

## 9. Pilot

- First pilot: a family business currently using paper, Excel and Tally.
- Run alongside the existing system for the first 1–2 months, and don't make the suite the only record until it has proven itself.
- Watch them use it and log every problem as an issue.

---

## 10. Portfolio angle

- Public demo with seeded fake data that resets nightly
- Write-ups: pluggable storage design, module registry, backup/restore and update safety, building a desktop app from Django
- Show tests, CI, signed releases and security docs in the README

---

## 11. Open decisions

1. **Orvin merge.** Decided: start fresh and merge Orvin later. To decide at Phase 2: does Orvin stay a separate paid product built on the suite (open core: free self-host, paid extras such as cloud backup), or is it fully absorbed? Reuse from Orvin: desktop launcher, single-instance lock, PyInstaller spec, tax engine, stock locations, CSV import. **Do not copy** its settings or anything containing secrets.
2. **Licence:** AGPL-3.0 (keeps hosted forks open) vs MIT/Apache-2.0 (maximum reuse). Leaning AGPL for an app, or Apache-2.0 if you want companies to embed it.
3. **Name and domain** (subdomain of ariv24.com to start?)
4. **UI kit:** which small CSS framework to vendor (e.g. Pico, Bootstrap, or Tailwind built at compile time).
5. **Hub mode security:** LAN HTTPS approach (self-signed + trust step, or Caddy with local CA).
