"""Database access to inventory (core.db_access). Orders moves stock through
`inventory.services`, so it declares `moving_stock`."""

from core.db_access import grant, read, write

ALL = (
    "inventory.StockLocation",
    "inventory.Product",
    "inventory.StockLevel",
    "inventory.StockMovement",
)


def reading_inventory(to):
    return read(to, *ALL)


def moving_stock(to):
    """Issue or receive stock (`issue_lines`/`receive_lines`): levels change,
    movements are added (never changed: Phase 7 step 5)."""
    return [
        reading_inventory(to),
        grant(to, ["INSERT", "UPDATE"], "inventory.StockLevel"),
        grant(to, ["INSERT"], "inventory.StockMovement"),
    ]


grants = [
    reading_inventory("inventory.view_inventory"),
    write("inventory.manage_inventory", "inventory.Product", "inventory.StockLocation"),
    *moving_stock("inventory.manage_inventory"),
    grant("inventory.manage_inventory", ["DELETE"], "inventory.StockLevel"),
]
