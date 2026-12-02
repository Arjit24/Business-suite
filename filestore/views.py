from django.contrib import messages
from django.core.exceptions import SuspiciousFileOperation
from django.core.files.storage import default_storage
from django.http import FileResponse, Http404
from django.shortcuts import redirect, render
from django.views.decorators.http import require_http_methods, require_safe

from core import audit, storage
from core.models import AuditEntry
from core.roles import Role, role_required

# Only product pictures are shown by address. Receipts and staff documents
# have their own pages, which check who may see them.
PUBLIC_TO_STAFF = ("products/",)

KINDS = {
    "products": "Product pictures",
    "expenses": "Receipts",
    "people": "Staff documents",
}


@require_safe
def media(request, path):
    """Product pictures, for signed-in users, wherever the files are kept."""
    if not path.startswith(PUBLIC_TO_STAFF):
        raise Http404
    try:
        handle = default_storage.open(path)
    except (FileNotFoundError, SuspiciousFileOperation, ValueError):
        raise Http404 from None
    response = FileResponse(handle)
    response["X-Content-Type-Options"] = "nosniff"
    response["Cache-Control"] = "private, max-age=3600"
    return response


@role_required(Role.OWNER)
@require_http_methods(["GET", "POST"])
def files_page(request):
    """Owners: where uploaded files are kept and how much space they take."""
    in_database = storage.in_database()
    if request.method == "POST":
        action = request.POST.get("action")
        if action == "move" and in_database:
            result = storage.move_local_files_to_database()
            audit.record(
                AuditEntry.Action.UPDATE,
                object_type="filestore.storedfile",
                object_label="Moved files from this computer into the database",
                changes={"moved": len(result["moved"]), "too_large": result["too_large"]},
            )
            moved = len(result["moved"])
            messages.success(request, f"Moved {moved} file{'s' if moved != 1 else ''}.")
            if result["too_large"]:
                messages.warning(
                    request,
                    f"{len(result['too_large'])} file(s) are over 10 MB and stay on this computer.",
                )
        elif action == "clear_cache":
            storage.clear_cache()
            messages.success(request, "Emptied the copies kept on this computer.")
        return redirect("files")
    groups = list(storage.usage())
    for group in groups:
        group["label"] = KINDS.get(group["folder"], group["folder"] or "Other files")
    return render(
        request,
        "filestore/files.html",
        {
            "in_database": in_database,
            "groups": groups,
            "total_bytes": sum(g["bytes"] for g in groups),
            "total_count": sum(g["count"] for g in groups),
            "local_count": len(storage.local_files()) if in_database else 0,
            "cache_bytes": storage.cache_size() if in_database else 0,
            "max_mb": storage.MAX_BYTES // (1024 * 1024),
        },
    )
