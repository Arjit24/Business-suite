"""Project-wide model rules from CLAUDE.md: UUID primary keys and timestamps everywhere."""

import pytest
from django.apps import apps
from django.db import models

from suite.settings.base import BASE_DIR


def suite_models():
    """Concrete models defined in this repo's apps (not Django's or third-party)."""
    found = []
    for config in apps.get_app_configs():
        path = BASE_DIR / config.path
        if not path.is_relative_to(BASE_DIR) or ".venv" in path.parts:
            continue
        found.extend(m for m in config.get_models() if not m._meta.proxy)
    return found


def test_suite_models_found():
    assert "core.User" in {m._meta.label for m in suite_models()}


@pytest.mark.parametrize("model", suite_models(), ids=lambda m: m._meta.label)
def test_uuid_primary_key(model):
    assert isinstance(model._meta.pk, models.UUIDField)


@pytest.mark.parametrize("model", suite_models(), ids=lambda m: m._meta.label)
def test_has_timestamps(model):
    created = model._meta.get_field("created_at")
    updated = model._meta.get_field("updated_at")
    assert created.auto_now_add
    assert updated.auto_now
