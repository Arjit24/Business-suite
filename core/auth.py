"""Sign-in helpers."""


def lockout_username(request, credentials) -> str | None:
    """Username as django-axes counts failures: lower-cased, like sign-in itself.

    Sign-in ignores case, so without this, "asha", "Asha" and "ASHA" would
    each get their own failure count and an attacker could triple their tries.
    """
    username = (credentials or {}).get("username") or request.POST.get("username")
    return username.strip().lower() if username else None
