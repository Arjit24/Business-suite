"""Who's off: a view of approved leave without its kind or reason (TimeAway).
Plain SQL that SQLite and Postgres both understand."""

import uuid

from django.db import migrations, models

VIEW = """
CREATE VIEW leave_timeaway AS
SELECT id, created_at, updated_at, employee_id, employee_name, starts_on, ends_on, half_day
FROM leave_leaverequest WHERE status = 'approved'
"""


class Migration(migrations.Migration):
    dependencies = [("leave", "0001_initial")]

    operations = [
        migrations.RunSQL(VIEW, "DROP VIEW IF EXISTS leave_timeaway"),
        migrations.CreateModel(
            name="TimeAway",
            fields=[
                (
                    "id",
                    models.UUIDField(
                        default=uuid.uuid4, editable=False, primary_key=True, serialize=False
                    ),
                ),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("updated_at", models.DateTimeField(auto_now=True)),
                ("employee_id", models.UUIDField()),
                ("employee_name", models.CharField(max_length=200)),
                ("starts_on", models.DateField()),
                ("ends_on", models.DateField()),
                ("half_day", models.BooleanField(default=False)),
            ],
            options={
                "db_table": "leave_timeaway",
                "ordering": ["starts_on", "employee_name"],
                "managed": False,
            },
        ),
    ]
