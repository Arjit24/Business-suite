"""The business's logo (core.logo): uploads, who may change it, where it shows."""

import io
import zipfile

import pytest
from django.core.exceptions import ValidationError
from django.core.files.storage import default_storage
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import override_settings
from django.urls import reverse
from PIL import Image

from core import backup, logo
from core.models import AuditEntry, BusinessProfile, User
from core.roles import Role, assign_role
from core.testing import logo_upload
from core.uploads import check_image

pytestmark = pytest.mark.django_db

URL = reverse("business_profile")
LOGO_URL = reverse("business_logo")


def picture(fmt="PNG", size=(300, 120), mode="RGBA"):
    return logo_upload(fmt, size, mode)


def user_with(role, name=None):
    user = User.objects.create_user(name or f"user-{role.name.lower() if role else 'none'}")
    assign_role(user, role)
    return user


@pytest.fixture
def business():
    profile = BusinessProfile.get()
    profile.name = "Leaf & Co"
    profile.currency = "EUR"
    profile.save()
    return profile


# --- the check ---------------------------------------------------------------


@pytest.mark.parametrize("fmt", ["PNG", "JPEG", "WEBP"])
def test_pictures_accepted(fmt):
    check_image(picture(fmt, mode="RGB"))


def test_svg_refused_with_a_clear_message():
    svg = SimpleUploadedFile("logo.svg", b'<svg xmlns="http://www.w3.org/2000/svg"><script/></svg>')
    with pytest.raises(ValidationError, match="SVG"):
        check_image(svg)


@pytest.mark.parametrize(
    "upload",
    [
        SimpleUploadedFile("logo.png", b"not a picture at all"),
        SimpleUploadedFile("logo.pdf", b"%PDF-1.4\n"),
    ],
)
def test_other_files_refused(upload):
    with pytest.raises(ValidationError, match="PNG, JPEG or WebP"):
        check_image(upload)


def test_gif_refused():
    with pytest.raises(ValidationError, match="PNG, JPEG or WebP"):
        check_image(picture("GIF", mode="RGB"))


def test_too_large_refused():
    big = SimpleUploadedFile("big.png", b"x" * (2 * 1024 * 1024 + 1))
    with pytest.raises(ValidationError, match="2 MB"):
        check_image(big, max_bytes=2 * 1024 * 1024)


def test_redrawn_as_a_small_png():
    data = logo.redraw(picture("JPEG", size=(3000, 1000), mode="RGB"))
    with Image.open(io.BytesIO(data)) as image:
        assert image.format == "PNG"
        assert image.size == (800, 267)


# --- who may change it --------------------------------------------------------


@pytest.mark.parametrize("role", [Role.OWNER, Role.MANAGER])
def test_owners_and_managers_upload_replace_and_remove(client, business, role):
    client.force_login(user_with(role))
    response = client.post(URL, {"action": "logo", "logo": picture()}, follow=True)
    assert b"Logo saved" in response.content
    first = BusinessProfile.get().logo.name
    assert first.startswith("logo/") and first.endswith(".png")
    assert default_storage.exists(first)

    client.post(URL, {"action": "logo", "logo": picture("JPEG", mode="RGB")})
    second = BusinessProfile.get().logo.name
    assert second != first
    assert default_storage.exists(second)
    assert not default_storage.exists(first)  # the old one is removed

    response = client.post(URL, {"action": "remove_logo"}, follow=True)
    assert b"Logo removed" in response.content
    assert not BusinessProfile.get().logo
    assert not default_storage.exists(second)


def test_bad_upload_shows_an_error(client, business):
    client.force_login(user_with(Role.OWNER))
    bad = SimpleUploadedFile("logo.svg", b"<svg></svg>")
    response = client.post(URL, {"action": "logo", "logo": bad})
    assert response.status_code == 200
    assert "SVG" in str(response.context["logo_form"].errors["logo"])
    assert not BusinessProfile.get().logo


def test_staff_cannot_change_it(client, business):
    client.force_login(user_with(Role.STAFF))
    assert client.post(URL, {"action": "logo", "logo": picture()}).status_code == 403
    assert client.post(URL, {"action": "remove_logo"}).status_code == 403
    assert not BusinessProfile.get().logo


def test_changes_are_audited(client, business):
    owner = user_with(Role.OWNER)
    client.force_login(owner)
    client.post(URL, {"action": "logo", "logo": picture()})
    name = BusinessProfile.get().logo.name
    client.post(URL, {"action": "remove_logo"})
    entries = AuditEntry.objects.filter(object_type="core.businessprofile").order_by("created_at")
    changed = [e for e in entries if "logo" in (e.changes or {})][-2:]
    assert [e.changes["logo"] for e in changed] == [["", name], [name, ""]]
    assert all(e.actor_id == owner.pk for e in changed)


# --- serving it ---------------------------------------------------------------


def test_served_without_sign_in_and_safely(client, business):
    assert client.get(LOGO_URL).status_code == 404  # none yet
    logo.save(picture())
    response = client.get(LOGO_URL)
    assert response.status_code == 200
    assert response["Content-Type"] == "image/png"
    assert response["X-Content-Type-Options"] == "nosniff"
    assert "sandbox" in response["Content-Security-Policy"]
    assert response.content.startswith(b"\x89PNG")


def test_only_the_logo_is_served(client, business):
    logo.save(picture())
    assert client.get(LOGO_URL + "?name=../suite.sqlite3").content.startswith(b"\x89PNG")
    assert client.get("/logo/products/x.png").status_code == 404


# --- where it shows -------------------------------------------------------------


def test_fallbacks_without_a_logo(client, business):
    client.force_login(user_with(Role.OWNER))
    page = client.get("/").content.decode()
    assert "suite/mark.svg" in page
    assert LOGO_URL not in page
    client.logout()
    assert "suite/mark-live.svg" in client.get(reverse("login")).content.decode()


def test_shown_in_the_sidebar_and_sign_in_page(client, business):
    logo.save(picture())
    client.force_login(user_with(Role.STAFF))
    page = client.get("/").content.decode()
    assert f'src="{LOGO_URL}?v=' in page
    assert "suite/mark.svg" not in page
    client.logout()
    page = client.get(reverse("login")).content.decode()
    assert f'src="{LOGO_URL}?v=' in page
    assert "suite/mark-live.svg" not in page


def test_version_changes_with_the_logo(business):
    logo.save(picture())
    first = logo.url(BusinessProfile.get(), signed_in=True)
    logo.save(picture())
    assert logo.url(BusinessProfile.get(), signed_in=True) != first


# --- team mode: the sign-in page can't read the database ------------------------


def test_team_mode_keeps_a_copy_for_the_sign_in_page(client, business, tmp_path):
    team = {"host": "db.example", "db": "suite", "business": "Leaf & Co"}
    with override_settings(SUITE_TEAM=team, SUITE_TEAM_DIR=tmp_path):
        logo.save(picture())
        copy = tmp_path / logo.LOCAL_COPY
        assert copy.read_bytes().startswith(b"\x89PNG")
        assert logo.url(None, signed_in=False).startswith(LOGO_URL + "?v=")
        response = client.get(LOGO_URL)  # signed out: the copy, not the database
        assert response.content == copy.read_bytes()

        logo.remove()
        assert not copy.exists()
        assert logo.url(None, signed_in=False) == ""
        assert client.get(LOGO_URL).status_code == 404


# --- backups --------------------------------------------------------------------


def test_backed_up_and_restored(business):
    logo.save(picture())
    name = BusinessProfile.get().logo.name
    data = default_storage.open(name).read()
    saved = io.BytesIO()
    backup.write_backup(saved, business_name="Leaf & Co")
    with zipfile.ZipFile(io.BytesIO(saved.getvalue())) as zf:
        assert any(n.endswith(name) for n in zf.namelist())

    logo.remove()
    assert not default_storage.exists(name)
    backup.restore(io.BytesIO(saved.getvalue()), user=user_with(Role.OWNER))
    assert BusinessProfile.get().logo.name == name
    assert default_storage.open(name).read() == data
