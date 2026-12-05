"""Inventory's steps in the getting-started guide (the "guide.steps" hook)."""

from core.hooks import GuideStep


def steps():
    from modules.inventory.models import Product

    return [
        GuideStep(
            key="inventory.first",
            title="Add your products and opening stock",
            text="What you sell, with its price and how many you have now. Bring in a "
            "whole list from a spreadsheet if you keep one.",
            url_name="inventory:product_create",
            action="Add a product",
            also=("or import a spreadsheet", "inventory:import_products"),
            done=lambda: Product.objects.exists(),
            order=40,
            icon="package-plus",
            permission="inventory.manage_inventory",
        )
    ]
