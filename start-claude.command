#!/bin/zsh
# Opens Claude Code in this project with the Phase 0 kickoff prompt.
cd "$(dirname "$0")" || exit 1

# Load the user's shell setup so `claude` is on PATH.
[ -f ~/.zshrc ] && source ~/.zshrc >/dev/null 2>&1

if ! command -v claude >/dev/null 2>&1; then
  echo "Claude Code isn't installed on this Mac."
  echo "Install it with:  curl -fsSL https://claude.ai/install.sh | bash"
  echo "Then double-click this file again."
  read -k1 "?Press any key to close..."
  exit 1
fi

# Start a git repo on first run.
[ -d .git ] || git init -q

claude "Read CLAUDE.md and docs/BUSINESS_SUITE_PLAN.md. We're starting Phase 0: foundation. Before writing feature code: (1) propose the Phase 0 task list as small, ordered steps, each a single commit with tests, and save it to docs/PHASE0_TASKS.md; (2) list any decisions you need from me (for example the UI kit or the licence), each with your recommendation. Then, once I approve, start with step 1: the repo scaffold (Django 5.2 project 'suite' with split settings base/desktop/server/test, requirements/{base,dev}.txt, ruff + pytest + pre-commit config, a GitHub Actions workflow running lint and tests on SQLite and Postgres, README.md, and a passing smoke test). Work in small steps and check in with me after each one."
