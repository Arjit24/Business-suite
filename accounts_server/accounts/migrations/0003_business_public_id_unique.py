"""Business IDs are required and unique, once 0002 has given every business one. A
migration of its own: on Postgres, changing the table in the same transaction as 0002's
updates can fail with "pending trigger events"."""

from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("accounts", "0002_business_website_sign_in")]

    operations = [
        migrations.AlterField(
            model_name="business",
            name="public_id",
            field=models.CharField(max_length=10, unique=True),
        ),
    ]
