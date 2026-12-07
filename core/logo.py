"""The business's logo: uploaded once by an Owner or Manager, shown to everyone.

It is kept on `BusinessProfile.logo`, in the suite's file storage
(core.storage): the media folder on a single computer, the database in team
mode, so every computer shows the same one, and backups carry it.

Whatever is uploaded (PNG, JPEG or WebP; `core.uploads.check_image`) is
redrawn as a PNG of at most MAX_SIDE pixels, which drops anything hidden in
the file. SVG is refused.

The logo is served at /logo/ (`business_logo`), without sign-in: the sign-in
and booking pages show it. Only that one file is served there, never a name
from the address. In team mode nobody can read the database before signing
in, so each computer keeps its own copy (LOCAL_COPY in the team folder),
refreshed whenever someone signed in there loads the logo.
"""

import io
import uuid
from pathlib import Path

from django.conf import settings
from django.contrib.auth.decorators import login_not_required
from django.core.files.base import ContentFile
from django.http import Http404, HttpResponse
from django.urls import reverse
from django.views.decorators.http import require_safe

from core.uploads import check_image

MAX_UPLOAD_BYTES = 2 * 1024 * 1024
MAX_SIDE = 800
LOCAL_COPY = "business-logo.png"


def _team_mode() -> bool:
    return bool(getattr(settings, "SUITE_TEAM", None))


def local_copy() -> Path | None:
    """Team mode: this computer's copy of the logo, for the sign-in page."""
    folder = getattr(settings, "SUITE_TEAM_DIR", None)
    return Path(folder) / LOCAL_COPY if _team_mode() and folder else None


def redraw(upload) -> bytes:
    """Check `upload` and return it as a PNG no larger than MAX_SIDE a side."""
    check_image(upload, what="The logo", max_bytes=MAX_UPLOAD_BYTES)
    from PIL import Image, ImageOps

    with Image.open(upload) as image:
        image = ImageOps.exif_transpose(image)
        image = image.convert("RGBA" if image.mode in ("RGBA", "LA", "P", "PA") else "RGB")
        image.thumbnail((MAX_SIDE, MAX_SIDE))
        out = io.BytesIO()
        image.save(out, "PNG", optimize=True)
    upload.seek(0)
    return out.getvalue()


def save(upload) -> None:
    """Make `upload` the business's logo, replacing (and removing) any old one.
    Raises ValidationError if it isn't a picture the suite accepts."""
    from core.models import BusinessProfile

    data = redraw(upload)
    profile = BusinessProfile.get()
    old = profile.logo.name
    profile.logo.save(f"{uuid.uuid4().hex}.png", ContentFile(data), save=False)
    # Only these columns: in team mode Managers may change no other (db_access.py).
    profile.save(update_fields=["logo", "updated_at"])  # audited: the file's name
    if old:
        profile.logo.storage.delete(old)
    _keep_copy(data)


def remove() -> bool:
    """Remove the logo; False if there wasn't one."""
    from core.models import BusinessProfile

    profile = BusinessProfile.get()
    if not profile.logo:
        return False
    old = profile.logo.name
    profile.logo = ""
    profile.save(update_fields=["logo", "updated_at"])
    profile.logo.storage.delete(old)
    _keep_copy(None)
    return True


def _keep_copy(data: bytes | None) -> None:
    path = local_copy()
    if path is None:
        return
    try:
        if data is None:
            path.unlink(missing_ok=True)
        elif not path.exists() or path.read_bytes() != data:
            path.write_bytes(data)
    except OSError:
        pass  # only the sign-in page goes without it


def url(profile, *, signed_in: bool) -> str:
    """The logo's address for a page, or "" when there's none (show the Orvel mark)."""
    if _team_mode() and not signed_in:
        path = local_copy()
        if path and path.is_file():
            return f"{reverse('business_logo')}?v={int(path.stat().st_mtime)}"
        return ""
    name = getattr(profile, "logo", None)
    name = name.name if name else ""
    if not name:
        if _team_mode() and signed_in:
            _keep_copy(None)  # removed on another computer
        return ""
    return f"{reverse('business_logo')}?v={Path(name).stem[:12]}"


def as_bytes(profile=None) -> bytes | None:
    """The logo's PNG bytes, or None (for PDFs)."""
    from core.models import BusinessProfile

    profile = profile or BusinessProfile.current()
    if not profile or not profile.logo:
        return None
    try:
        with profile.logo.open("rb") as handle:
            return handle.read()
    except (FileNotFoundError, OSError, ValueError):
        return None


@login_not_required
@require_safe
def view(request):
    """The logo, for every page that shows the business (also before sign-in)."""
    from core.models import BusinessProfile

    signed_in = request.user.is_authenticated
    if _team_mode() and not signed_in:
        path = local_copy()
        if not path or not path.is_file():
            raise Http404
        data = path.read_bytes()
    else:
        data = as_bytes(BusinessProfile.current())
        if data is None:
            raise Http404
        if _team_mode():
            _keep_copy(data)
    response = HttpResponse(data, content_type="image/png")
    response["X-Content-Type-Options"] = "nosniff"
    response["Content-Security-Policy"] = "default-src 'none'; sandbox"
    response["Cache-Control"] = "private, max-age=86400"
    return response
