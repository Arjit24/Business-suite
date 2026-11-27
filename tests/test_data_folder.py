import os
import stat
import sys

import pytest
from django.core.exceptions import ImproperlyConfigured

from suite import paths
from suite.secret_key import load_or_create_secret_key

posix_only = pytest.mark.skipif(sys.platform == "win32", reason="POSIX permissions")


def mode(path):
    return stat.S_IMODE(path.stat().st_mode)


# --- data folder -----------------------------------------------------------


def test_env_override_is_created(monkeypatch, tmp_path):
    target = tmp_path / "nested" / "data"
    monkeypatch.setenv("SUITE_DATA_DIR", str(target))
    assert paths.data_dir() == target.resolve()
    assert target.is_dir()


@posix_only
def test_new_data_folder_is_owner_only(monkeypatch, tmp_path):
    target = tmp_path / "data"
    monkeypatch.setenv("SUITE_DATA_DIR", str(target))
    paths.data_dir()
    assert mode(target) == 0o700


def test_default_uses_platform_user_data_folder(monkeypatch, tmp_path):
    calls = []

    def fake_user_data_path(appname, appauthor):
        calls.append((appname, appauthor))
        return tmp_path / "platform"

    monkeypatch.delenv("SUITE_DATA_DIR", raising=False)
    monkeypatch.setattr(paths.platformdirs, "user_data_path", fake_user_data_path)
    assert paths.data_dir() == tmp_path / "platform"
    assert calls == [("BusinessSuite", False)]


def test_empty_env_override_is_ignored(monkeypatch, tmp_path):
    monkeypatch.setenv("SUITE_DATA_DIR", "")
    monkeypatch.setattr(paths.platformdirs, "user_data_path", lambda *a, **k: tmp_path / "p")
    assert paths.data_dir() == tmp_path / "p"


# --- secret key ------------------------------------------------------------


@pytest.fixture
def no_env_key(monkeypatch):
    monkeypatch.delenv("SUITE_SECRET_KEY", raising=False)


def test_key_generated_once_and_reused(no_env_key, tmp_path):
    first = load_or_create_secret_key(tmp_path)
    assert len(first) >= 50
    assert (tmp_path / "secret_key").read_text() == first
    assert load_or_create_secret_key(tmp_path) == first


def test_keys_differ_between_installs(no_env_key, tmp_path):
    (tmp_path / "a").mkdir()
    (tmp_path / "b").mkdir()
    assert load_or_create_secret_key(tmp_path / "a") != load_or_create_secret_key(tmp_path / "b")


@posix_only
def test_key_file_is_owner_only(no_env_key, tmp_path):
    load_or_create_secret_key(tmp_path)
    assert mode(tmp_path / "secret_key") == 0o600


def test_no_temp_files_left_behind(no_env_key, tmp_path):
    load_or_create_secret_key(tmp_path)
    assert [p.name for p in tmp_path.iterdir()] == ["secret_key"]


def test_env_key_wins_and_writes_nothing(monkeypatch, tmp_path):
    monkeypatch.setenv("SUITE_SECRET_KEY", "from-env")
    assert load_or_create_secret_key(tmp_path) == "from-env"
    assert not (tmp_path / "secret_key").exists()


def test_existing_key_file_is_read(no_env_key, tmp_path):
    (tmp_path / "secret_key").write_text("x" * 60 + "\n")
    assert load_or_create_secret_key(tmp_path) == "x" * 60


@pytest.mark.parametrize("content", ["", "   \n", "too-short"])
def test_empty_or_short_key_file_fails(no_env_key, tmp_path, content):
    (tmp_path / "secret_key").write_text(content)
    with pytest.raises(ImproperlyConfigured, match="Delete it"):
        load_or_create_secret_key(tmp_path)


def test_concurrent_start_keeps_first_key(no_env_key, tmp_path, monkeypatch):
    """If another process writes the key between our check and our link, use theirs."""
    theirs = "t" * 60
    real_link = os.link

    def link_after_other_process(src, dst):
        (tmp_path / "secret_key").write_text(theirs)
        return real_link(src, dst)

    monkeypatch.setattr(os, "link", link_after_other_process)
    assert load_or_create_secret_key(tmp_path) == theirs
    assert [p.name for p in tmp_path.iterdir()] == ["secret_key"]
