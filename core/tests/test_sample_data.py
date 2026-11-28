import pytest
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import override_settings

from contacts.models import Contact
from core import modules
from core.models import BusinessProfile, User
from core.roles import Role, assign_role

pytestmark = pytest.mark.django_db


@pytest.fixture
def owner(tmp_path):
    user = User.objects.create_user("owner")
    assign_role(user, Role.OWNER)
    with override_settings(MEDIA_ROOT=tmp_path):
        yield user


def test_fills_an_empty_install(owner, client):
    call_command("sample_data", months=2, stdout=None)
    assert BusinessProfile.get().currency == "INR"
    assert modules.is_enabled("leave") and modules.is_enabled("appointments")
    from modules.inventory.services import low_stock
    from modules.orders.models import Document

    assert Contact.objects.filter(is_customer=True).count() >= 10
    assert Document.objects.filter(kind="invoice").count() >= 10
    assert low_stock().exists()
    # The existing Owner becomes the founder; the staff accounts it makes can't sign in.
    assert owner.employee.name == "Asha Rao"
    assert not User.objects.get(username="ravi").has_usable_password()
    client.force_login(owner)
    assert client.get("/").status_code == 200


def test_refuses_an_install_with_records(owner):
    Contact.objects.create(name="A real customer")
    with pytest.raises(CommandError, match="already has contacts"):
        call_command("sample_data")
