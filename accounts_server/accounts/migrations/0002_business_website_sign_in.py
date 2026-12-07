"""Business IDs and website passwords (docs/PHASE8_ACCOUNTS.md, step 5b).

Existing businesses get a random business ID; they have no website password until an Owner
sets one with the business number (or from the app)."""

import secrets

from django.db import migrations, models


def give_ids(apps, schema_editor):
    Business = apps.get_model("accounts", "Business")
    taken = set()
    for business in Business.objects.filter(public_id__isnull=True).only("id"):
        while True:
            candidate = "".join(secrets.choice("0123456789") for _ in range(10))
            if candidate not in taken:
                break
        taken.add(candidate)
        Business.objects.filter(pk=business.pk).update(public_id=candidate)


class Migration(migrations.Migration):
    dependencies = [("accounts", "0001_initial")]

    operations = [
        migrations.AddField(
            model_name="business",
            name="public_id",
            field=models.CharField(max_length=10, null=True),
        ),
        migrations.RunPython(give_ids, migrations.RunPython.noop),
        migrations.AddField(
            model_name="business",
            name="password_hash",
            field=models.CharField(blank=True, default="", max_length=200),
        ),
        migrations.AddField(
            model_name="business",
            name="password_set_at",
            field=models.DateTimeField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name="business",
            name="label_key_wrapped",
            field=models.BinaryField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name="business",
            name="label",
            field=models.BinaryField(blank=True, null=True),
        ),
    ]
