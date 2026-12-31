"""Database access to orders (core.db_access). Modules that put work on an
invoice or a quote through `orders.services` declare `making_documents`."""

from contacts.db_access import reading_contacts
from core.db_access import grant, read, write
from modules.inventory.db_access import moving_stock

DOCUMENTS = ("orders.Document", "orders.DocumentLine", "orders.DocumentTax")
ALL = (
    *DOCUMENTS,
    "orders.Payment",
    "orders.TaxRate",
    "orders.ProductTax",
    "orders.NumberSequence",
    "orders.RecurringInvoice",
)


def reading_orders(to):
    """Documents, payments and settings, as lists, reports and PDFs read them."""
    return [read(to, *ALL), reading_contacts(to)]


def making_documents(to):
    """A draft quote or invoice through `orders.services.create_quote/create_invoice`
    (a module's own permission, e.g. putting time on an invoice). The database's
    rules on lines read the document and its payments (Phase 7 step 5)."""
    return [
        *reading_orders(to),
        write(to, "orders.DocumentLine", "orders.DocumentTax"),
        grant(to, ["INSERT", "UPDATE"], "orders.Document", "orders.NumberSequence"),
    ]


grants = [
    *reading_orders("orders.view_orders"),
    *making_documents("orders.manage_orders"),
    write("orders.manage_orders", *DOCUMENTS, "orders.RecurringInvoice"),
    # Issuing and receiving move stock when Inventory is on.
    *moving_stock("orders.manage_orders"),
    write("orders.record_payments", "orders.Payment"),
    grant("orders.record_payments", ["UPDATE"], "orders.Document"),
    write("orders.manage_order_settings", "orders.TaxRate", "orders.NumberSequence"),
    # A product's usual tax is a field on its page (modules.orders.product_tax).
    read("inventory.manage_inventory", "orders.TaxRate", "orders.ProductTax"),
    write("inventory.manage_inventory", "orders.ProductTax"),
    # Emailing a document from another person's computer in team mode: it
    # waits for an Owner's computer to send it (core.mailer).
    grant("orders.manage_orders", ["INSERT"], "core.OutgoingEmail"),
]
