"""CRM's steps in the getting-started guide (the "guide.steps" hook)."""

from core.hooks import GuideStep


def steps():
    from modules.crm.models import Deal

    return [
        GuideStep(
            key="crm.first_deal",
            title="Track your first deal",
            text="Follow a sale from first call to won, with reminders to follow up.",
            url_name="crm:deal_create",
            action="Add a deal",
            also=("or a lead", "crm:lead_create"),
            done=lambda: Deal.objects.exists(),
            order=50,
            icon="handshake",
            permission="crm.manage_crm",
        )
    ]
