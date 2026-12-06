"""People's steps in the getting-started guide (the "guide.steps" hook)."""

from core.hooks import GuideStep


def steps():
    from modules.people.models import Employee

    return [
        GuideStep(
            key="people.first",
            title="Add the people who work here",
            text="Their job, who they report to and how to reach them. Leave and "
            "time off build on these records.",
            url_name="people:create",
            action="Add an employee",
            done=lambda: Employee.objects.exists(),
            order=35,
            icon="user-plus",
            permission="people.manage_people",
        )
    ]
