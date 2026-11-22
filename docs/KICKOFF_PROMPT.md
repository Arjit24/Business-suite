# Kickoff prompt for Claude Code

Paste this into Claude Code from the project folder to start Phase 0.

---

Read `CLAUDE.md` and `docs/BUSINESS_SUITE_PLAN.md`. We're starting **Phase 0: foundation**.

Before writing feature code:
1. Propose the Phase 0 task list as small, ordered steps (each one a single commit with tests), and save it to `docs/PHASE0_TASKS.md`.
2. List any decisions you need from me (for example the UI kit or the licence), each with your recommendation.

Then, once I approve, start with step 1: the repo scaffold (Django 5.2 project `suite` with split settings `base/desktop/server/test`, `requirements/{base,dev}.txt`, ruff + pytest + pre-commit config, a GitHub Actions workflow running lint and tests on SQLite and Postgres, `.gitignore`, `README.md`, and a passing smoke test).

Work in small steps and check in with me after each one.
