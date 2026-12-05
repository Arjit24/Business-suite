# Orvel developer commands (macOS and Linux; Windows: see README).
#
#   make dev    set up .venv, migrate, and run the dev server on http://127.0.0.1:8000
#               (another port: make dev PORT=8001)
#   make test   migration check + pytest (set DATABASE_URL=postgres://... for Postgres)
#   make lint   ruff check + ruff format --check
#   make accounts-test   the accounts server's tests (accounts_server/)

# Python 3.12: a uv-managed one if uv is installed, else python3.12 on PATH.
# Override with `make dev PYTHON=/path/to/python3.12`.
PYTHON ?= $(shell uv python find 3.12 2>/dev/null || command -v python3.12 2>/dev/null || echo python3.12)
PORT ?= 8000
VENV := .venv
BIN := $(VENV)/bin
STAMP := $(VENV)/.installed

.DEFAULT_GOAL := help
.PHONY: help dev install migrate run test lint format check clean accounts-test

help:
	@echo "make dev     set up, migrate and run the dev server"
	@echo "make test    migration check and the test suite"
	@echo "make lint    ruff lint and format check"
	@echo "make format  apply ruff fixes and formatting"
	@echo "make check   Django system checks"
	@echo "make accounts-test  the accounts server's tests (accounts_server/)"
	@echo "make clean   remove .venv and caches"

install: $(STAMP)

# Re-runs when the requirements change.
$(STAMP): requirements/base.txt requirements/dev.txt
	@test -x $(BIN)/python || $(PYTHON) -m venv $(VENV)
	@$(BIN)/python -c "import sys; v = sys.version_info[:2]; sys.exit(0 if v == (3, 12) else \"Need Python 3.12 in .venv, found %d.%d. Delete .venv and set PYTHON.\" % v)"
	$(BIN)/python -m pip install --quiet --upgrade pip
	$(BIN)/python -m pip install --quiet -r requirements/dev.txt
	@if [ -d .git ]; then $(BIN)/pre-commit install >/dev/null; fi
	@touch $@

migrate: install
	SUITE_DEBUG=1 $(BIN)/python manage.py migrate

run: install
	SUITE_DEBUG=1 $(BIN)/python manage.py runserver 127.0.0.1:$(PORT)

dev: migrate run

test: install
	$(BIN)/python manage.py makemigrations --check --dry-run --settings=suite.settings.test
	$(BIN)/pytest

lint: install
	$(BIN)/ruff check .
	$(BIN)/ruff format --check .

format: install
	$(BIN)/ruff check --fix .
	$(BIN)/ruff format .

# The accounts server is its own project; the app's .venv has everything it needs.
accounts-test: install
	cd accounts_server && ../$(BIN)/python manage.py makemigrations --check --dry-run --settings=server.settings_test
	cd accounts_server && ../$(BIN)/pytest

check: install
	$(BIN)/python manage.py check --settings=suite.settings.test

clean:
	rm -rf $(VENV) .pytest_cache .ruff_cache
	find . -name __pycache__ -type d -prune -exec rm -rf {} +
