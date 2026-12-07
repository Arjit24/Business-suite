"""The JSON API under ``/v1/``. Binary values are base64url without padding; errors are
``{"error": code, "detail": text}``. No cookies, sessions or logins: Owner actions carry the
business number or an Owner device's signature on every request."""

import functools
import json

from django.http import HttpResponse, JsonResponse
from django.views.decorators.csrf import csrf_exempt

from . import ratelimit, services, signing, turnstile
from .models import Member
from .services import ApiError

ROLES = {r.value for r in Member.Role}


def _error(status: int, code: str, detail: str, retry_after: int | None = None) -> JsonResponse:
    response = JsonResponse({"error": code, "detail": detail}, status=status)
    if retry_after:
        response["Retry-After"] = str(retry_after)
    return response


def api(kind: str, methods: tuple[str, ...]):
    """Method check, the per-address limit for ``kind``, and errors as JSON."""

    def decorate(view):
        @csrf_exempt
        @functools.wraps(view)
        def wrapper(request, *args, **kwargs):
            if request.method not in methods:
                response = _error(405, "bad_request", "Method not allowed.")
                response["Allow"] = ", ".join(methods)
                return response
            try:
                ratelimit.hit(request, kind)
                return view(request, *args, **kwargs)
            except ratelimit.RateLimited as error:
                return _error(429, "rate_limited", "Too many requests.", error.retry_after)
            except ApiError as error:
                return _error(error.status, error.code, error.detail, error.retry_after)

        return wrapper

    return decorate


def _body(request) -> dict:
    if not request.body:
        return {}
    try:
        data = json.loads(request.body)
    except (ValueError, UnicodeDecodeError):
        raise ApiError(400, "bad_request", "The body must be JSON.") from None
    if not isinstance(data, dict):
        raise ApiError(400, "bad_request", "The body must be a JSON object.")
    return data


def _binary(value, name: str, *, size: int | None = None, max_size: int | None = None) -> bytes:
    try:
        data = signing.b64decode(value)
    except ValueError:
        raise ApiError(400, "bad_request", f"{name} must be base64url without padding.") from None
    if size is not None and len(data) != size:
        raise ApiError(400, "bad_request", f"{name} must be {size} bytes.")
    if max_size is not None and len(data) > max_size:
        raise ApiError(400, "bad_request", f"{name} is too long.")
    return data


def _label(data: dict) -> bytes | None:
    value = data.get("label")
    if value is None:
        return None
    return _binary(value, "label", max_size=services.MAX_LABEL_BYTES)


def _text(data: dict, name: str) -> str:
    value = data.get(name)
    if not isinstance(value, str) or not value or len(value) > 200:
        raise ApiError(400, "bad_request", f"Missing {name}.")
    return value


@api("create_business", ("POST",))
def businesses(request):
    data = _body(request)
    try:
        turnstile.check(data.get("turnstile_token"))
    except turnstile.TurnstileFailed:
        raise ApiError(403, "turnstile_failed", "The spam check didn't pass.") from None
    business, business_number, owner, owner_number = services.create_business(_label(data))
    return JsonResponse(
        {
            "business_id": str(business.id),
            "public_id": business.public_id,
            "business_number": business_number,
            "member_id": str(owner.id),
            "member_number": owner_number,
            "role": owner.role,
        },
        status=201,
    )


@api("number", ("POST",))
def devices(request):
    data = _body(request)
    public_key = _binary(data.get("public_key"), "public_key", size=32)
    device, token = services.enrol_device(_text(data, "member_number"), public_key)
    member = device.member
    return JsonResponse(
        {
            "device_id": str(device.id),
            "member_id": str(member.id),
            "business_id": str(member.business_id),
            "role": member.role,
            "token": token,
        },
        status=201,
    )


@api("challenge", ("GET",))
def challenge(request):
    nonce, expires_at = services.new_challenge()
    return JsonResponse({"nonce": nonce, "expires_at": services.iso(expires_at)})


@api("token", ("POST",))
def tokens(request):
    data = _body(request)
    signature = _binary(data.get("signature"), "signature", size=64)
    token = services.refresh(_text(data, "device_id"), _text(data, "nonce"), signature)
    return JsonResponse({"token": token})


@api("keys", ("GET",))
def keys(request):
    ring = signing.key_ring()
    return JsonResponse(
        {
            "current": ring[-1].kid,
            "keys": [
                {
                    "kid": key.kid,
                    "public_key": key.public,
                    "endorsed_by": key.endorsed_by,
                    "endorsement": signing.b64encode(key.endorsement) if key.endorsement else None,
                }
                for key in ring
            ],
        }
    )


# --- Owner actions --------------------------------------------------------------------------


def _owner_business(request):
    """The business an Owner request acts for: by business number, or by a signature from
    one of its Owners' devices over this exact request."""
    authorization = request.headers.get("Authorization", "")
    if authorization.startswith("Business "):
        ratelimit.hit(request, "number")
        return services.owner_by_business_number(authorization.removeprefix("Business "))
    device_id = request.headers.get("Orvel-Device")
    nonce = request.headers.get("Orvel-Nonce")
    signature = request.headers.get("Orvel-Signature")
    if not (device_id and nonce and signature):
        raise ApiError(401, "not_authorised", "Sign the request or give the business number.")
    return services.owner_by_device(
        device_id,
        nonce,
        _binary(signature, "Orvel-Signature", size=64),
        request.method,
        request.path,
        request.body,
    )


def _member_json(member: Member) -> dict:
    return {
        "id": str(member.id),
        "role": member.role,
        "status": member.status,
        "label": signing.b64encode(bytes(member.label)) if member.label is not None else None,
        "number_tail": member.number_tail,
        "created_at": services.iso(member.created_at),
        "devices": [
            {
                "id": str(device.id),
                "status": device.status,
                "created_at": services.iso(device.created_at),
                "last_sync_at": services.iso(device.last_sync_at) if device.last_sync_at else None,
            }
            for device in member.devices.all()
        ],
    }


def _role(data: dict) -> str:
    role = data.get("role")
    if role not in ROLES:
        raise ApiError(400, "bad_request", "role must be owner, manager or staff.")
    return role


@api("owner", ("GET", "POST"))
def members(request):
    business = _owner_business(request)
    if request.method == "GET":
        listed = (
            business.members.order_by("created_at", "id")
            .select_related("business")
            .prefetch_related("devices")
        )
        return JsonResponse(
            {
                "business_id": str(business.id),
                "public_id": business.public_id,
                "members": [_member_json(m) for m in listed],
            }
        )
    data = _body(request)
    member, number = services.add_member(business, _role(data), _label(data))
    return JsonResponse(
        {"member_id": str(member.id), "member_number": number, "role": member.role}, status=201
    )


@api("owner", ("PATCH",))
def member(request, member_id):
    business = _owner_business(request)
    data = _body(request)
    changes = {}
    if "role" in data:
        changes["role"] = _role(data)
    if "label" in data:
        changes["label"] = _label(data)
    if "status" in data:
        if data["status"] != Member.Status.REVOKED:
            raise ApiError(400, "bad_request", 'status can only be set to "revoked".')
        changes["status"] = Member.Status.REVOKED
    if not changes:
        raise ApiError(400, "bad_request", "Nothing to change.")
    updated = services.update_member(business, member_id, changes)
    return JsonResponse(_member_json(updated))


@api("owner", ("POST",))
def reissue(request, member_id):
    business = _owner_business(request)
    updated, number = services.reissue(business, member_id)
    return JsonResponse({"member_id": str(updated.id), "member_number": number})


@api("owner", ("POST",))
def close(request):
    """Close the business's account for good; afterwards everything answers ``revoked``."""
    business = services.close_business(_owner_business(request))
    return JsonResponse({"business_id": str(business.id), "status": business.status})


@api("owner", ("PUT",))
def website(request):
    """Set the website password (as a proof derived from it), the label key wrapped under
    it and, when given, the business's encrypted name as ``label`` (docs/PHASE8_ACCOUNTS.md,
    step 5b)."""
    business = _owner_business(request)
    data = _body(request)
    proof = _binary(data.get("proof"), "proof", size=services.PROOF_BYTES)
    wrapped = _binary(data.get("wrapped_key"), "wrapped_key", size=services.WRAPPED_KEY_BYTES)
    extra = {}
    if "label" in data:
        extra["label"] = _label(data)
    business = services.set_website_password(business, proof, wrapped, **extra)
    return JsonResponse({"business_id": str(business.id), "public_id": business.public_id})


@api("owner", ("DELETE",))
def device(request, device_id):
    business = _owner_business(request)
    services.revoke_device(business, device_id)
    return HttpResponse(status=204)
