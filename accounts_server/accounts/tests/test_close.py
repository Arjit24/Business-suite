"""Closing an account (POST /v1/business/close): afterwards everything answers revoked."""

import pytest

from accounts.models import Business, Device, Member


def test_closing_by_business_number_revokes_everything(api, business):
    number = business["business_number"]
    staff = api.as_business("POST", "/v1/members", number, {"role": "staff", "label": "c2VhbGVk"})
    enrolled, staff_key = api.enrol(staff.json()["member_number"])
    assert enrolled.status_code == 201

    response = api.as_business("POST", "/v1/business/close", number)
    assert response.status_code == 200
    assert response.json() == {"business_id": business["business_id"], "status": "closed"}

    assert Business.objects.get().status == "closed"
    assert set(Member.objects.values_list("status", flat=True)) == {"revoked"}
    assert not Member.objects.exclude(label=None).exists()  # labels deleted
    assert set(Device.objects.values_list("status", flat=True)) == {"revoked"}

    # Every door now says revoked.
    owner_refresh = api.refresh(business["device_id"], business["key"])
    staff_refresh = api.refresh(enrolled.json()["device_id"], staff_key)
    again, _ = api.enrol(staff.json()["member_number"])
    listing = api.as_business("GET", "/v1/members", number)
    signed = api.as_device("GET", "/v1/members", business["device_id"], business["key"])
    twice = api.as_business("POST", "/v1/business/close", number)
    for answer in (owner_refresh, staff_refresh, again, listing, signed, twice):
        assert answer.status_code == 403, answer.content
        assert answer.json()["error"] == "revoked"


def test_closing_by_an_owner_device(api, business):
    response = api.as_device(
        "POST", "/v1/business/close", business["device_id"], business["key"], {}
    )
    assert response.status_code == 200
    assert Business.objects.get().status == "closed"


@pytest.mark.parametrize("role", ["manager", "staff"])
def test_only_owners_close(api, business, role):
    number = business["business_number"]
    added = api.as_business("POST", "/v1/members", number, {"role": role}).json()
    enrolled, key = api.enrol(added["member_number"])
    response = api.as_device("POST", "/v1/business/close", enrolled.json()["device_id"], key, {})
    assert response.status_code == 403 and response.json()["error"] == "not_authorised"
    assert api.call("POST", "/v1/business/close").status_code == 401
    assert Business.objects.get().status == "active"


def test_close_needs_post(api, business):
    response = api.as_business("GET", "/v1/business/close", business["business_number"])
    assert response.status_code == 405
