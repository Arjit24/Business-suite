"""GST details kept next to the suite's own records. They point at contacts and
products by id (no foreign keys into other apps), so the plugin can be
switched off without touching them."""

from django.db import models

from core.models import Audited, BaseModel
from plugins.india_gst import gstin
from plugins.india_gst.states import CHOICES


class GstBusiness(Audited, BaseModel):
    """The business's own registration (one row)."""

    gstin = models.CharField("GSTIN", max_length=15, blank=True, validators=[gstin.validate])
    state = models.CharField("state", max_length=2, blank=True, choices=CHOICES)

    class Meta:
        verbose_name = "GST registration"

    def __str__(self):
        return self.gstin or "GST registration"

    @classmethod
    def get(cls) -> "GstBusiness":
        found = cls.objects.first()
        return found if found is not None else cls.objects.create()

    @property
    def state_code(self) -> str:
        return self.state or gstin.state_of(self.gstin)


class ContactGst(Audited, BaseModel):
    contact_id = models.UUIDField(unique=True)
    gstin = models.CharField("GSTIN", max_length=15, blank=True, validators=[gstin.validate])
    state = models.CharField("state", max_length=2, blank=True, choices=CHOICES)

    class Meta:
        verbose_name = "contact GST details"
        verbose_name_plural = "contact GST details"

    def __str__(self):
        return self.gstin or f"GST details of {self.contact_id}"

    @property
    def state_code(self) -> str:
        return self.state or gstin.state_of(self.gstin)


class ProductGst(Audited, BaseModel):
    product_id = models.UUIDField(unique=True)
    hsn = models.CharField(
        "HSN/SAC code",
        max_length=8,
        blank=True,
        help_text="4 to 8 digits: HSN for goods, SAC for services.",
    )

    class Meta:
        verbose_name = "product HSN/SAC code"

    def __str__(self):
        return self.hsn
