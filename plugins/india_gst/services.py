"""The GST rules: which tax lines a document gets, and what its PDF shows."""

import re
from decimal import Decimal

from django import forms
from django.core.exceptions import ValidationError

from core.hooks import ExtraField, TaxLine
from plugins.india_gst import gstin, words
from plugins.india_gst.models import ContactGst, GstBusiness, ProductGst
from plugins.india_gst.states import CHOICES, UTGST_STATES, label

GST_NAME = re.compile(r"^\s*GST\b", re.IGNORECASE)  # "GST 18%", "gst", not "IGST"
HSN = re.compile(r"^\d{4}(\d{2}){0,2}$")
STANDARD_RATES = (Decimal("0"), Decimal("5"), Decimal("12"), Decimal("18"), Decimal("28"))


def contact_gst(contact_id) -> ContactGst | None:
    if not contact_id:
        return None
    return ContactGst.objects.filter(contact_id=contact_id).first()


def supply(document) -> dict:
    """Where the supply takes place and whether it crosses a state border.
    The place of supply is the contact's state, else the business's."""
    business = GstBusiness.get().state_code
    other = contact_gst(document.contact_id)
    place = (other.state_code if other else "") or business
    inter = bool(business and place and place != business)
    return {"business": business, "place": place, "inter_state": inter, "contact": other}


def is_gst(line) -> bool:
    if line.tax_rate is not None and GST_NAME.match(line.tax_rate.name):
        return True
    return bool(GST_NAME.match(line.name))


def split_taxes(taxes, document):
    """Hook "orders.document_taxes": each GST rate becomes CGST + SGST (or
    UTGST) within a state, or IGST between states. Taxes that came from a
    GST rate before (when a quote becomes an invoice, or the customer
    changes) are worked out again from that rate."""
    where = supply(document)
    result, done = [], set()
    for line in taxes:
        if not is_gst(line):
            result.append(line)
            continue
        source = line.tax_rate if line.tax_rate is not None else None
        key = source.pk if source is not None else (line.name, line.rate)
        if key in done:
            continue
        done.add(key)
        rate = Decimal(source.rate if source is not None else line.rate)
        if where["inter_state"]:
            result.append(TaxLine("IGST", rate, source))
        else:
            half = rate / 2
            state_tax = "UTGST" if where["place"] in UTGST_STATES else "SGST"
            result += [TaxLine("CGST", half, source), TaxLine(state_tax, half, source)]
    return result


# --- forms and pages -----------------------------------------------------------


class GstinField(forms.CharField):
    def __init__(self, **kwargs):
        super().__init__(
            label="GSTIN", max_length=20, required=False, validators=[gstin.validate], **kwargs
        )

    def clean(self, value):
        return gstin.normalise(super().clean(value))


def _state_field(help_text=""):
    return forms.ChoiceField(
        label="State (GST)", choices=CHOICES, required=False, help_text=help_text
    )


def _hsn(value):
    if value and not HSN.match(value):
        raise ValidationError("An HSN or SAC code is 4, 6 or 8 digits.")


def extra_fields(form_key, instance):
    """Hook "form.extra_fields"."""
    if form_key == "core.businessprofile":
        business = GstBusiness.get()

        def save_business(_profile, value, field):
            setattr(business, field, value)
            if not business.state:  # an empty state is taken from the GSTIN
                business.state = gstin.state_of(business.gstin)
            business.save()

        return [
            ExtraField(
                "gst_gstin",
                GstinField(),
                business.gstin,
                lambda p, v: save_business(p, v, "gstin"),
            ),
            ExtraField(
                "gst_state",
                _state_field("Where the business is registered. Taken from the GSTIN if empty."),
                business.state,
                lambda p, v: save_business(p, v, "state"),
            ),
        ]
    if form_key == "contacts.contact":
        found = contact_gst(instance.pk) if instance else None

        def save_contact(contact, value, field):
            row, _ = ContactGst.objects.get_or_create(contact_id=contact.pk)
            setattr(row, field, value)
            if not row.state:  # an empty state is taken from the GSTIN
                row.state = gstin.state_of(row.gstin)
            row.save()

        return [
            ExtraField(
                "gst_gstin",
                GstinField(help_text="For a registered business. Shown on tax invoices."),
                found.gstin if found else "",
                lambda c, v: save_contact(c, v, "gstin"),
                after="phone",
            ),
            ExtraField(
                "gst_state",
                _state_field("Decides CGST and SGST (same state) or IGST (another state)."),
                found.state if found else "",
                lambda c, v: save_contact(c, v, "state"),
                after="gst_gstin",
            ),
        ]
    if form_key == "inventory.product":
        found = ProductGst.objects.filter(product_id=instance.pk).first() if instance else None

        def save_product(product, value):
            ProductGst.objects.update_or_create(
                product_id=product.pk, defaults={"hsn": value or ""}
            )

        return [
            ExtraField(
                "gst_hsn",
                forms.CharField(
                    label="HSN/SAC code",
                    max_length=8,
                    required=False,
                    validators=[_hsn],
                    help_text="4 to 8 digits. Printed on tax invoices.",
                ),
                found.hsn if found else "",
                save_product,
                after="category",
            )
        ]
    return []


def extra_rows(page_key, instance):
    """Hook "page.extra_rows"."""
    if page_key == "contacts.contact":
        found = contact_gst(instance.pk)
        if found and (found.gstin or found.state_code):
            return [("GSTIN", found.gstin or "—"), ("State (GST)", label(found.state_code))]
    elif page_key == "inventory.product":
        found = ProductGst.objects.filter(product_id=instance.pk).first()
        if found and found.hsn:
            return [("HSN/SAC", found.hsn)]
    elif page_key == "orders.document":
        where = supply(instance)
        if where["place"]:
            rows = [("Place of supply", label(where["place"]))]
            rows.append(
                ("Supply", "Between states (IGST)" if where["inter_state"] else "Within the state")
            )
            return rows
    return []


def pdf_extras(document):
    """Hook "orders.pdf": a tax invoice's GSTINs, place of supply, HSN codes and
    the amount in words."""
    business = GstBusiness.get()
    where = supply(document)
    other = where["contact"]
    product_ids = [line.product_id for line in document.lines.all() if line.product_id]
    codes = dict(
        ProductGst.objects.filter(product_id__in=product_ids).values_list("product_id", "hsn")
    )
    extras = {
        "seller_lines": [f"GSTIN: {business.gstin}"] if business.gstin else [],
        "buyer_lines": [],
        "columns": [("HSN/SAC", lambda line: codes.get(line.product_id, ""))] if codes else [],
        "notes": [],
    }
    if other and other.gstin:
        extras["buyer_lines"].append(f"GSTIN: {other.gstin}")
    if where["place"]:
        extras["buyer_lines"].append(f"Place of supply: {label(where['place'])}")
    if document.kind == "invoice" and business.gstin:
        extras["title"] = "Tax invoice"
    if (document.currency or "").upper() == "INR":
        extras["notes"].append(f"Amount in words: {words.rupees(document.total)}")
    return extras
