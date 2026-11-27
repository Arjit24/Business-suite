from dataclasses import replace

import pytest
from django.core.management import call_command
from django.test import override_settings

from core import hooks, modules
from core.modules import ModuleManifest, enable

pytestmark = pytest.mark.django_db


def answer_double(value, **_):
    return value * 2


def answer_list(*_args):
    return ["a", "b"]


def answer_none(*_args):
    return None


def answer_boom(*_args):
    raise RuntimeError("broken plugin")


@pytest.fixture
def with_hooks(monkeypatch):
    """Give the Projects manifest some hooks for the test."""

    def use(**answers):
        original = modules.get_manifest("projects")
        patched = replace(original, hooks={k: f"{__name__}.{v}" for k, v in answers.items()})
        registry = modules._registry()
        monkeypatch.setitem(registry, "projects", replace(registry["projects"], manifest=patched))
        enable("contacts")
        enable("projects")

    return use


def test_only_switched_on_modules_answer(with_hooks):
    with_hooks(**{"page.extra_rows": "answer_list"})
    assert hooks.collect("page.extra_rows", "x", None) == ["a", "b"]
    modules.disable("projects")
    assert hooks.collect("page.extra_rows", "x", None) == []


def test_pipe_and_nones(with_hooks):
    with_hooks(**{"orders.document_taxes": "answer_double", "page.extra_rows": "answer_none"})
    assert hooks.pipe("orders.document_taxes", 3) == 6
    assert hooks.collect("page.extra_rows", "x", None) == []


def test_a_broken_hook_is_skipped_in_production(with_hooks):
    with_hooks(**{"page.extra_rows": "answer_boom"})
    with pytest.raises(RuntimeError):
        hooks.collect("page.extra_rows", "x", None)  # tests raise
    with override_settings(SUITE_HOOKS_RAISE=False):
        assert hooks.collect("page.extra_rows", "x", None) == []


def test_unknown_hook_names_are_refused():
    with pytest.raises(KeyError):
        hooks.collect("nope")
    from types import SimpleNamespace

    bad = ModuleManifest(key="x", name="X", version="1", hooks={"nope": "core.hooks.collect"})
    found = [modules.Discovered(SimpleNamespace(name="modules.x"), bad)]
    assert ("core.E016", "Module 'x' answers unknown hook 'nope'.") in modules.manifest_errors(
        found
    )
    missing = replace(bad, hooks={"orders.pdf": "plugins.nothing.here"})
    found = [modules.Discovered(SimpleNamespace(name="modules.x"), missing)]
    assert [code for code, _ in modules.manifest_errors(found)] == ["core.E016"]
    call_command("check")  # the real manifests are fine
