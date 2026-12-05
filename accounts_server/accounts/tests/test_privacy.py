"""The server keeps no personal data: no addresses or request bodies in logs, no columns that
could hold them."""

import io
import logging
import logging.config

import pytest
from django.apps import apps
from django.conf import settings
from django.test import RequestFactory, override_settings

from accounts.log import DropPrivateData, PrivateFormatter, scrub

ADDRESS = "203.0.113.42"
ADDRESS6 = "2001:db8::7:42"
SECRET_BODY = '{"member_number": "M7QK-4M2X-9TRD-E61H-PZ0W"}'


@pytest.fixture
def captured():
    """The project's own LOGGING, writing to a string."""
    logging.config.dictConfig(settings.LOGGING)
    stream = io.StringIO()
    handler = logging.getLogger().handlers[0]
    old = handler.setStream(stream)
    yield stream
    handler.setStream(old)


def test_formatter_drops_addresses_and_the_request(captured):
    request = RequestFactory().post(
        "/v1/devices",
        data=SECRET_BODY,
        content_type="application/json",
        REMOTE_ADDR=ADDRESS,
        HTTP_CF_CONNECTING_IP=ADDRESS6,
    )
    logging.getLogger("django.request").error(
        "Failed for %s and [%s]: %s", ADDRESS, ADDRESS6, "boom", extra={"request": request}
    )
    output = captured.getvalue()
    assert "boom" in output
    assert ADDRESS not in output and ADDRESS6 not in output
    assert "M7QK" not in output and "member_number" not in output


def test_filter_removes_the_request_attribute():
    record = logging.LogRecord("django.request", logging.ERROR, __file__, 1, "x", (), None)
    record.request = object()
    record.server_time = "now"
    assert DropPrivateData().filter(record)
    assert not hasattr(record, "request") and not hasattr(record, "server_time")
    assert PrivateFormatter().format(record) == "ERROR django.request: x"


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        (f"from {ADDRESS}", "from [address]"),
        (f"from {ADDRESS6}.", "from [address]."),
        ("from ::1", "from [address]"),
        ("1.2.3.4.5, 10:30:00 and 999.1.1.1", "1.2.3.4.5, 10:30:00 and 999.1.1.1"),
        ("uuid 6f1d5b2e-0000-4000-8000-000000000000", "uuid 6f1d5b2e-0000-4000-8000-000000000000"),
    ],
)
def test_scrub(text, expected):
    assert scrub(text) == expected


@override_settings(DEBUG=False, DEBUG_PROPAGATE_EXCEPTIONS=False)
def test_a_failing_request_logs_no_address_or_body(captured, client, db, monkeypatch):
    from accounts import services

    def explode(*args, **kwargs):
        raise RuntimeError("unexpected")

    monkeypatch.setattr(services, "enrol_device", explode)
    client.raise_request_exception = False
    response = client.post(
        "/v1/devices",
        data='{"member_number": "M7QK-4M2X-9TRD-E61H-PZ0W", "public_key": "%s"}' % ("A" * 43),
        content_type="application/json",
        REMOTE_ADDR=ADDRESS,
        HTTP_CF_CONNECTING_IP=ADDRESS,
    )
    assert response.status_code == 500
    output = captured.getvalue()
    assert "unexpected" in output  # the error itself is logged
    assert ADDRESS not in output and "M7QK" not in output


def test_the_development_server_access_log_is_silenced():
    assert settings.LOGGING["loggers"]["django.server"]["handlers"] == []


def test_no_column_could_hold_an_address_or_a_name():
    suspicious = ("ip", "address", "addr", "email", "name", "phone", "agent", "host")
    for model in apps.get_app_config("accounts").get_models():
        for field in model._meta.get_fields():
            parts = field.name.lower().split("_")
            assert not set(parts) & set(suspicious), f"{model.__name__}.{field.name}"
