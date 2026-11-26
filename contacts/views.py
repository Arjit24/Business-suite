from django.contrib import messages
from django.contrib.auth.decorators import permission_required
from django.core.paginator import Paginator
from django.db.models import ProtectedError
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_http_methods

from contacts import services
from contacts.forms import ContactForm
from contacts.models import Contact

VIEW = "contacts.view_contacts"
MANAGE = "contacts.manage_contacts"
DELETE = "contacts.delete_contacts"
PAGE_SIZE = 50


@permission_required(VIEW, raise_exception=True)
def index(request):
    """List with search and filters. HTMX requests get only the results part."""
    q = request.GET.get("q", "")
    kind = request.GET.get("kind", "")
    role = request.GET.get("role", "")
    results = services.search_contacts(q, kind=kind, role=role)
    page = Paginator(results, PAGE_SIZE).get_page(request.GET.get("page"))
    context = {
        "page": page,
        "q": q,
        "kind": kind,
        "role": role,
        "kinds": Contact.Kind.choices,
        "roles": services.ROLES,
    }
    template = (
        "contacts/_results.html" if request.headers.get("HX-Request") else "contacts/list.html"
    )
    return render(request, template, context)


@permission_required(VIEW, raise_exception=True)
def detail(request, pk):
    contact = get_object_or_404(Contact.objects.select_related("company"), pk=pk)
    return render(
        request, "contacts/detail.html", {"contact": contact, "people": contact.people.all()}
    )


@permission_required(MANAGE, raise_exception=True)
@require_http_methods(["GET", "POST"])
def create(request):
    initial = {"kind": request.GET.get("kind")} if request.GET.get("kind") in services.KINDS else {}
    form = ContactForm(request.POST or None, initial=initial)
    if request.method == "POST" and form.is_valid():
        contact = form.save()
        messages.success(request, f"Added {contact}.")
        return redirect(contact)
    return render(request, "contacts/form.html", {"form": form, "contact": None})


@permission_required(MANAGE, raise_exception=True)
@require_http_methods(["GET", "POST"])
def edit(request, pk):
    contact = get_object_or_404(Contact, pk=pk)
    form = ContactForm(request.POST or None, instance=contact)
    if request.method == "POST" and form.is_valid():
        form.save()
        messages.success(request, f"Saved {contact}.")
        return redirect(contact)
    return render(request, "contacts/form.html", {"form": form, "contact": contact})


@permission_required(DELETE, raise_exception=True)
@require_http_methods(["GET", "POST"])
def delete(request, pk):
    contact = get_object_or_404(Contact, pk=pk)
    if request.method == "POST":
        name = str(contact)
        try:
            services.delete_contact(contact)
        except ProtectedError:
            messages.error(
                request,
                f"{name} is used elsewhere (on documents or deals), so it can't be deleted.",
            )
            return redirect(contact)
        messages.success(request, f"Deleted {name}.")
        return redirect("contacts:index")
    return render(
        request,
        "contacts/confirm_delete.html",
        {"contact": contact, "people_count": contact.people.count()},
    )
