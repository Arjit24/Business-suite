"""The usual categories, made at install time rather than on first use
(services.categories still makes them if they're missing). In team mode only
`manage_expenses` may add categories, so Staff recording first can't."""

from django.db import migrations

DEFAULT_CATEGORIES = [  # as services.DEFAULT_CATEGORIES
    "Rent",
    "Salaries",
    "Utilities",
    "Supplies",
    "Travel",
    "Marketing",
    "Software",
    "Repairs",
    "Bank charges",
    "Other",
]


def forward(apps, schema_editor):
    Category = apps.get_model("expenses", "Category")
    found = Category.objects.using(schema_editor.connection.alias)
    if found.exists():
        return
    found.bulk_create(  # no audit entries: nobody made them
        Category(name=name, position=i) for i, name in enumerate(DEFAULT_CATEGORIES)
    )


class Migration(migrations.Migration):
    dependencies = [("expenses", "0001_initial")]

    operations = [migrations.RunPython(forward, migrations.RunPython.noop)]
