"""Telling desktop users about a newer version (core.updates). The network is
always faked."""

import io
import json
import logging
import urllib.error
from datetime import UTC, datetime, timedelta

import pytest
from django.urls import reverse

from core import updates
from core.models import AuditEntry, User
from core.roles import Role, assign_role
from suite import __version__

URL = "https://orvel.ariv24.com/version.json"
DOWNLOAD = "https://orvel.ariv24.com/#download"
NEWER = "99.0.0"


class Server:
    def __init__(self):
        self.requests = []
        self.answer = {"version": NEWER, "url": DOWNLOAD}

    def urlopen(self, request, **options):
        self.requests.append(request)
        if isinstance(self.answer, Exception):
            raise self.answer
        answer = self.answer
        return io.BytesIO(answer if isinstance(answer, bytes) else json.dumps(answer).encode())


@pytest.fixture
def server(monkeypatch, settings, tmp_path):
    settings.SUITE_UPDATE_URL = URL
    settings.SUITE_UPDATE_STATE = tmp_path / "update.json"
    fake = Server()
    monkeypatch.setattr(updates.urllib.request, "urlopen", fake.urlopen)
    return fake


def age(settings, key, **span):
    data = json.loads(settings.SUITE_UPDATE_STATE.read_text())
    data[key] = (datetime.now(UTC) - timedelta(**span)).isoformat()
    settings.SUITE_UPDATE_STATE.write_text(json.dumps(data))


def signed_in(client, role):
    user = User.objects.create_user(f"u{int(role)}", password="x")
    assign_role(user, role)
    client.force_login(user)


def test_windows_hears_only_about_what_it_can_install(server, monkeypatch):
    server.answer = {"version": NEWER, "url": DOWNLOAD, "windows": __version__}
    monkeypatch.setattr(updates.sys, "platform", "win32")
    assert updates.check(force=True) is True
    assert updates.available() is None
    monkeypatch.setattr(updates.sys, "platform", "darwin")
    updates.check(force=True)
    assert updates.available()["version"] == NEWER


def test_newer_version_is_available(server):
    assert updates.available() is None
    assert updates.check() is True
    assert updates.available() == {"version": NEWER, "url": DOWNLOAD}


@pytest.mark.parametrize("version", [__version__, f"{__version__}.0", "0.0.1"])
def test_same_or_older_version_is_not(server, version):
    server.answer = {"version": version, "url": DOWNLOAD}
    assert updates.check() is True
    assert updates.available() is None


@pytest.mark.parametrize(
    "answer",
    [
        b"not json",
        b"[]",
        {"url": DOWNLOAD},
        {"version": "9", "url": DOWNLOAD},
        {"version": "9.0\n", "url": DOWNLOAD},
        {"version": "9.0-beta", "url": DOWNLOAD},
        b'{"version": "99.0.0", "pad": "' + b"x" * updates.MAX_BYTES + b'"}',
        urllib.error.URLError("offline"),
    ],
)
def test_bad_answers_are_logged_not_raised(server, answer, caplog):
    server.answer = answer
    with caplog.at_level(logging.INFO, logger="core.updates"):
        assert updates.check() is False
    assert updates.available() is None and updates.checked_at() is None
    assert "Couldn't check" in caplog.text


@pytest.mark.parametrize(
    "url",
    ["http://orvel.ariv24.com/x", "https://orvel.ariv24.com.evil.example/", "javascript:x", None],
)
def test_links_only_go_to_our_site(server, url):
    server.answer = {"version": NEWER, "url": url}
    updates.check()
    assert updates.available()["url"] == updates.SITE


def test_once_a_day(server, settings):
    updates.check()
    assert updates.check() is None
    age(settings, "checked_at", hours=23)
    assert updates.check() is None
    age(settings, "checked_at", hours=25)
    assert updates.check() is True
    assert updates.check(force=True) is True
    assert len(server.requests) == 3


def test_failure_waits_an_hour_and_keeps_the_last_answer(server, settings):
    updates.check()
    server.answer = OSError("offline")
    assert updates.check(force=True) is False
    age(settings, "checked_at", hours=25)
    assert updates.check() is None
    age(settings, "failed_at", minutes=61)
    assert updates.check() is False
    assert updates.available()["version"] == NEWER


def test_switched_off(server):
    assert updates.is_on()
    updates.set_enabled(False)
    assert not updates.is_on()
    assert updates.check() is None and updates.check(force=True) is None
    assert server.requests == []
    updates.set_enabled(True)
    assert updates.check() is True


def test_off_without_an_address(server, settings):
    updates.check()
    settings.SUITE_UPDATE_URL = ""
    assert not updates.is_on() and updates.check(force=True) is None
    assert updates.available() is None
    assert len(server.requests) == 1


def test_request_says_nothing_about_the_install(server):
    updates.check()
    request = server.requests[0]
    assert request.full_url == URL and request.data is None
    assert request.header_items() == [("User-agent", "Orvel")]


@pytest.mark.django_db
@pytest.mark.parametrize(
    "role, seen", [(Role.OWNER, True), (Role.MANAGER, True), (Role.STAFF, False)]
)
def test_banner(client, server, role, seen):
    updates.check()
    signed_in(client, role)
    page = client.get("/").content.decode()
    assert (f"Orvel {NEWER} is available. You have {__version__}." in page) is seen
    assert (DOWNLOAD in page) is seen
    assert len(server.requests) == 1  # pages never go to the network


@pytest.mark.django_db
@pytest.mark.parametrize("role", [Role.MANAGER, Role.STAFF])
def test_page_is_for_owners(client, server, role):
    signed_in(client, role)
    assert client.get(reverse("updates")).status_code == 403
    assert client.post(reverse("updates"), {"action": "check"}).status_code == 403
    assert server.requests == []


@pytest.mark.django_db
def test_owner_checks_and_switches_off(client, server):
    signed_in(client, Role.OWNER)
    page = client.get(reverse("updates")).content.decode()
    assert "It sends nothing about you or your business." in page
    assert server.requests == []
    page = client.post(reverse("updates"), {"action": "check"}, follow=True).content.decode()
    assert NEWER in page and len(server.requests) == 1
    client.post(reverse("updates"), {"action": "save"})
    assert not updates.is_on()
    entry = AuditEntry.objects.get(object_type="updates")
    assert entry.changes == {"enabled": [True, False]}
    client.post(reverse("updates"), {"action": "save", "enabled": "on"})
    assert updates.is_on()


@pytest.mark.django_db
def test_page_on_a_server(client, settings):
    settings.SUITE_UPDATE_URL = ""
    signed_in(client, Role.OWNER)
    page = client.get(reverse("updates")).content.decode()
    assert "Updates are handled where the server is run." in page
    assert "Check now" not in page
