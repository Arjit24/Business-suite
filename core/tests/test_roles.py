import importlib

import pytest
from django.apps import apps
from django.contrib.auth.models import AnonymousUser, Group
from django.core.exceptions import PermissionDenied
from django.http import HttpResponse
from django.shortcuts import resolve_url
from django.test import RequestFactory
from django.views import View

from core.models import User
from core.roles import (
    ROLE_GROUP_NAMES,
    Role,
    RoleRequiredMixin,
    assign_role,
    get_role,
    has_role,
    role_required,
)

roles_migration = importlib.import_module("core.migrations.0002_roles")

pytestmark = pytest.mark.django_db


def make_user(username, role=None, **extra):
    user = User.objects.create_user(username, **extra)
    if role is not None:
        assign_role(user, role)
    return User.objects.get(pk=user.pk)  # fresh object, no cached role


# --- migration --------------------------------------------------------------


def test_migration_created_role_groups():
    assert set(Group.objects.values_list("name", flat=True)) >= {"Owner", "Manager", "Staff"}


def test_migration_names_match_role_enum():
    assert sorted(roles_migration.ROLE_GROUP_NAMES) == sorted(ROLE_GROUP_NAMES)


def test_migration_is_idempotent_and_reversible():
    roles_migration.create_roles(apps, None)
    assert Group.objects.filter(name__in=ROLE_GROUP_NAMES).count() == 3
    roles_migration.delete_roles(apps, None)
    assert not Group.objects.filter(name__in=ROLE_GROUP_NAMES).exists()
    roles_migration.create_roles(apps, None)
    assert Group.objects.filter(name__in=ROLE_GROUP_NAMES).count() == 3


# --- role checks ------------------------------------------------------------


@pytest.mark.parametrize(
    ("role", "passes"),
    [
        (Role.OWNER, {Role.OWNER, Role.MANAGER, Role.STAFF}),
        (Role.MANAGER, {Role.MANAGER, Role.STAFF}),
        (Role.STAFF, {Role.STAFF}),
    ],
)
def test_roles_are_ranked(role, passes):
    user = make_user("u", role)
    assert get_role(user) == role
    assert {r for r in Role if has_role(user, r)} == passes


def test_user_without_role_passes_nothing():
    user = make_user("u")
    assert get_role(user) is None
    assert not any(has_role(user, r) for r in Role)


def test_superuser_counts_as_owner():
    user = User.objects.create_superuser("root")
    assert get_role(user) == Role.OWNER


def test_inactive_user_has_no_role():
    user = make_user("u", Role.OWNER, is_active=False)
    assert get_role(user) is None
    assert not has_role(user, Role.STAFF)


def test_anonymous_and_none_have_no_role():
    assert get_role(AnonymousUser()) is None
    assert get_role(None) is None


def test_other_groups_are_ignored():
    user = make_user("u")
    user.groups.add(Group.objects.create(name="Bookkeepers"))
    assert get_role(User.objects.get(pk=user.pk)) is None


def test_assign_role_replaces_previous_role():
    user = make_user("u", Role.OWNER)
    assign_role(user, Role.STAFF)
    assert get_role(user) == Role.STAFF
    assert list(user.groups.values_list("name", flat=True)) == ["Staff"]


def test_assign_none_removes_role_but_keeps_other_groups():
    user = make_user("u", Role.MANAGER)
    user.groups.add(Group.objects.create(name="Bookkeepers"))
    assign_role(user, None)
    assert get_role(user) is None
    assert list(user.groups.values_list("name", flat=True)) == ["Bookkeepers"]


def test_role_is_cached_per_user_object(django_assert_num_queries):
    user = make_user("u", Role.MANAGER)
    with django_assert_num_queries(1):
        has_role(user, Role.STAFF)
        has_role(user, Role.OWNER)
        get_role(user)


# --- decorator and mixin ----------------------------------------------------


@role_required(Role.MANAGER)
def manager_view(request):
    return HttpResponse("ok")


class ManagerView(RoleRequiredMixin, View):
    required_role = Role.MANAGER

    def get(self, request):
        return HttpResponse("ok")


class MissingRoleView(RoleRequiredMixin, View):
    def get(self, request):
        return HttpResponse("ok")


VIEWS = [manager_view, ManagerView.as_view()]


def request_as(user):
    request = RequestFactory().get("/reports/?month=11")
    request.user = user
    return request


@pytest.mark.parametrize("view", VIEWS)
def test_signed_out_user_redirected_to_login(view, settings):
    response = view(request_as(AnonymousUser()))
    assert response.status_code == 302
    assert response["Location"].startswith(resolve_url(settings.LOGIN_URL))
    assert "next=/reports/%3Fmonth%3D11" in response["Location"]


@pytest.mark.parametrize("view", VIEWS)
@pytest.mark.parametrize("role", [None, Role.STAFF])
def test_lower_role_forbidden(view, role):
    with pytest.raises(PermissionDenied):
        view(request_as(make_user("u", role)))


@pytest.mark.parametrize("view", VIEWS)
@pytest.mark.parametrize("role", [Role.MANAGER, Role.OWNER])
def test_required_role_or_higher_allowed(view, role):
    response = view(request_as(make_user("u", role)))
    assert response.status_code == 200


def test_mixin_without_required_role_is_an_error():
    with pytest.raises(TypeError, match="required_role"):
        MissingRoleView.as_view()(request_as(make_user("u", Role.OWNER)))
