import json

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from accounts import ratelimit, services
from accounts.signing import b64encode, public_bytes


@pytest.fixture(autouse=True)
def _fresh_limits():
    ratelimit.reset()
    yield
    ratelimit.reset()


class Api:
    """A JSON client for /v1/."""

    def __init__(self, client):
        self.client = client

    def call(self, method, path, data=None, **headers):
        send = getattr(self.client, method.lower())
        if data is None:
            return send(path, headers=headers)
        return send(path, data=json.dumps(data), content_type="application/json", headers=headers)

    def create_business(self, **data):
        response = self.call("POST", "/v1/businesses", {"turnstile_token": "x", **data})
        assert response.status_code == 201, response.content
        return response.json()

    def enrol(self, member_number, key=None):
        key = key or Ed25519PrivateKey.generate()
        response = self.call(
            "POST",
            "/v1/devices",
            {
                "member_number": member_number,
                "public_key": b64encode(public_bytes(key.public_key())),
            },
        )
        return response, key

    def nonce(self):
        return self.client.get("/v1/challenge").json()["nonce"]

    def refresh(self, device_id, key, nonce=None):
        nonce = nonce or self.nonce()
        signature = key.sign(services.token_message(device_id, nonce))
        return self.call(
            "POST",
            "/v1/tokens",
            {"device_id": device_id, "nonce": nonce, "signature": b64encode(signature)},
        )

    def as_device(self, method, path, device_id, key, data=None, nonce=None):
        """An Owner request signed by a device."""
        nonce = nonce or self.nonce()
        body = json.dumps(data).encode() if data is not None else b""
        signature = key.sign(services.request_message(device_id, nonce, method, path, body))
        return self.call(
            method,
            path,
            data,
            **{
                "Orvel-Device": device_id,
                "Orvel-Nonce": nonce,
                "Orvel-Signature": b64encode(signature),
            },
        )

    def as_business(self, method, path, business_number, data=None):
        return self.call(method, path, data, Authorization=f"Business {business_number}")


@pytest.fixture
def api(client, db):
    return Api(client)


@pytest.fixture
def business(api):
    """A new business with its Owner enrolled on one device."""
    created = api.create_business()
    response, key = api.enrol(created["member_number"])
    assert response.status_code == 201, response.content
    created["device_id"] = response.json()["device_id"]
    created["token"] = response.json()["token"]
    created["key"] = key
    return created
