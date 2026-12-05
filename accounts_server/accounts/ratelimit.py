"""Rate limits per visitor, counted in memory only.

Addresses are never stored or logged: counters are keyed by an HMAC of the address with a
random salt made when the process starts, and they vanish when it stops. Each worker process
counts on its own, so the real limit is the setting times the number of workers.
"""

import hashlib
import hmac
import math
import secrets
import threading
import time

from django.conf import settings

_SALT = secrets.token_bytes(32)
_lock = threading.Lock()
_counters: dict[tuple[str, str], tuple[float, int]] = {}  # (kind, key) → (window end, count)
_PRUNE_AT = 10_000


class RateLimited(Exception):
    def __init__(self, retry_after: int):
        super().__init__(f"Too many requests; try again in {retry_after} s.")
        self.retry_after = max(1, retry_after)


def client_key(request) -> str:
    header = settings.ACCOUNTS_CLIENT_IP_HEADER
    address = (request.META.get(header) if header else None) or request.META.get("REMOTE_ADDR", "")
    return hmac.new(_SALT, address.strip().encode(), hashlib.sha256).hexdigest()


def hit(request, kind: str) -> None:
    """Count one request of ``kind``; ``RateLimited`` once the limit is passed."""
    limit, window = settings.ACCOUNTS_RATE_LIMITS[kind]
    key = (kind, client_key(request))
    now = time.monotonic()
    with _lock:
        if len(_counters) > _PRUNE_AT:
            for stale in [k for k, (end, _) in _counters.items() if end <= now]:
                del _counters[stale]
        end, count = _counters.get(key, (0.0, 0))
        if end <= now:
            end, count = now + window, 0
        count += 1
        _counters[key] = (end, count)
    if count > limit:
        raise RateLimited(math.ceil(end - now))


def reset() -> None:
    with _lock:
        _counters.clear()
