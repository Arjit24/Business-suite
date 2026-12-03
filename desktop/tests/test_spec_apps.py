"""The desktop build bundles every app of ours that Django loads by name."""

import ast
from pathlib import Path

from django.conf import settings

SPEC = Path(__file__).resolve().parents[1] / "business_suite.spec"


def _spec_apps() -> set[str]:
    for node in ast.walk(ast.parse(SPEC.read_text())):
        if isinstance(node, ast.Assign) and getattr(node.targets[0], "id", "") == "APPS":
            return set(ast.literal_eval(node.value))
    raise AssertionError("APPS not found in the spec")


def test_every_installed_app_of_ours_is_bundled():
    ours = {
        app.split(".")[0]
        for app in settings.INSTALLED_APPS
        if (Path(settings.BASE_DIR) / app.split(".")[0]).is_dir()
    }
    assert ours - _spec_apps() == set()
