import uuid

import pytest
from django.contrib.auth import authenticate, get_user_model
from django.contrib.auth.hashers import make_password
from django.core.exceptions import ValidationError
from django.core.management import call_command
from django.db import IntegrityError, transaction
from django.test import RequestFactory, override_settings

from core.models import User
from suite.settings import base

PASSWORD = "correct-horse-battery-staple"

real_hashers = override_settings(PASSWORD_HASHERS=base.PASSWORD_HASHERS)


def sign_in(username, password):
    # django-axes needs the request to count failures, as in a real sign-in.
    return authenticate(RequestFactory().post("/"), username=username, password=password)


def test_custom_user_model_is_active():
    assert get_user_model() is User


def test_argon2_is_the_default_hasher():
    assert base.PASSWORD_HASHERS[0] == "django.contrib.auth.hashers.Argon2PasswordHasher"


@real_hashers
@pytest.mark.django_db
def test_password_stored_with_argon2():
    user = User.objects.create_user("asha", password=PASSWORD)
    user.refresh_from_db()
    assert user.password.startswith("argon2$")
    assert PASSWORD not in user.password
    assert user.check_password(PASSWORD)


@real_hashers
@pytest.mark.django_db
def test_old_pbkdf2_hash_upgraded_on_login():
    user = User.objects.create_user("asha")
    user.password = make_password(PASSWORD, hasher="pbkdf2_sha256")
    user.save()
    assert sign_in("asha", PASSWORD) == user
    user.refresh_from_db()
    assert user.password.startswith("argon2$")


@pytest.mark.django_db
def test_primary_key_is_uuid_and_timestamps_set():
    user = User.objects.create_user("asha")
    assert isinstance(user.pk, uuid.UUID)
    assert user.created_at is not None
    assert user.updated_at >= user.created_at


@pytest.mark.django_db
def test_updated_at_changes_on_save():
    user = User.objects.create_user("asha")
    before = user.updated_at
    user.first_name = "Asha"
    user.save()
    assert user.updated_at > before


@pytest.mark.django_db
def test_username_unique_ignoring_case_in_database():
    User.objects.create_user("Asha")
    with pytest.raises(IntegrityError), transaction.atomic():
        User.objects.create_user("asha")


@pytest.mark.django_db
def test_username_unique_ignoring_case_in_validation():
    User.objects.create_user("Asha")
    with pytest.raises(ValidationError, match="already exists"):
        User(username="ASHA").validate_constraints()


@pytest.mark.django_db
def test_sign_in_ignores_username_case():
    user = User.objects.create_user("Asha", password=PASSWORD)
    assert sign_in("asha", PASSWORD) == user
    assert sign_in("ASHA", PASSWORD) == user
    assert sign_in("asha", "wrong") is None


@pytest.mark.django_db
def test_email_is_optional():
    user = User.objects.create_user("counter1", password=PASSWORD)
    user.full_clean()
    assert user.email == ""


@pytest.mark.django_db
def test_createsuperuser_without_email(monkeypatch):
    monkeypatch.setenv("DJANGO_SUPERUSER_PASSWORD", PASSWORD)
    call_command("createsuperuser", "--noinput", "--username", "owner", verbosity=0)
    owner = User.objects.get(username="owner")
    assert owner.is_superuser
    assert owner.email == ""
