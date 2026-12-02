"""Database access to India GST (core.db_access). Registration numbers show
on contacts, products and invoices, so everyone reads them; they're saved
with the contact or product they belong to."""

from core.db_access import EVERYONE, read, write

ALL = ("india_gst.GstBusiness", "india_gst.ContactGst", "india_gst.ProductGst")

grants = [
    read(EVERYONE, *ALL),
    write("india_gst.manage_gst", "india_gst.GstBusiness"),
    write("contacts.manage_contacts", "india_gst.ContactGst"),
    write("inventory.manage_inventory", "india_gst.ProductGst"),
]
