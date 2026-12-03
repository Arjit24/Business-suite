"""The usual kinds of leave, made at install time rather than on first use
(services.leave_types still makes them if they're missing). In team mode
only `manage_leave` may add kinds, so Staff opening Leave first can't."""

from decimal import Decimal

from django.db import migrations

DEFAULT_TYPES = [
    # name, days a year, paid, needs approval (as services.DEFAULT_TYPES)
    ("Annual leave", Decimal("20"), True, True),
    ("Sick leave", Decimal("10"), True, False),
    ("Unpaid leave", None, False, True),
]


def forward(apps, schema_editor):
    LeaveType = apps.get_model("leave", "LeaveType")
    found = LeaveType.objects.using(schema_editor.connection.alias)
    if found.exists():
        return
    found.bulk_create(  # no audit entries: nobody made them
        LeaveType(name=name, allowance=allowance, paid=paid, needs_approval=approval, position=i)
        for i, (name, allowance, paid, approval) in enumerate(DEFAULT_TYPES)
    )


class Migration(migrations.Migration):
    dependencies = [("leave", "0002_time_away")]

    operations = [migrations.RunPython(forward, migrations.RunPython.noop)]
