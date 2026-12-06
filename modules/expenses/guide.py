"""Expenses' steps in the getting-started guide (the "guide.steps" hook)."""

from core.hooks import GuideStep


def steps():
    from modules.expenses.models import Expense

    return [
        GuideStep(
            key="expenses.first",
            title="Record an expense",
            text="What you spend, with a photo of the receipt.",
            url_name="expenses:create",
            action="Add an expense",
            done=lambda: Expense.objects.exists(),
            order=70,
            icon="wallet",
            permission="expenses.record_expenses",
        )
    ]
