"""The usual pipeline stages, made at install time rather than on first use
(services.stages still makes them if they're missing). In team mode only
`manage_pipeline` may add stages, so Staff opening CRM first can't."""

from django.db import migrations

DEFAULT_STAGES = [  # as services.DEFAULT_STAGES
    ("New", 10, "open"),
    ("Qualified", 25, "open"),
    ("Proposal", 50, "open"),
    ("Negotiation", 75, "open"),
    ("Won", 100, "won"),
    ("Lost", 0, "lost"),
]


def forward(apps, schema_editor):
    Stage = apps.get_model("crm", "Stage")
    found = Stage.objects.using(schema_editor.connection.alias)
    if found.exists():
        return
    found.bulk_create(  # no audit entries: nobody made them
        Stage(name=name, position=i, probability=probability, outcome=outcome)
        for i, (name, probability, outcome) in enumerate(DEFAULT_STAGES)
    )


class Migration(migrations.Migration):
    dependencies = [("crm", "0001_initial")]

    operations = [migrations.RunPython(forward, migrations.RunPython.noop)]
