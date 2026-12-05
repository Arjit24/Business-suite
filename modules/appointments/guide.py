"""Appointments' steps in the getting-started guide (the "guide.steps" hook)."""

from core.hooks import GuideStep


def steps():
    from modules.appointments.models import OpeningHours, Service

    return [
        GuideStep(
            key="appointments.services",
            title="Set up what customers can book",
            text="Your services and how long they take, then your opening hours.",
            url_name="appointments:service_create",
            action="Add a service",
            also=("Opening hours", "appointments:hours"),
            done=lambda: Service.objects.exists() and OpeningHours.objects.exists(),
            order=45,
            icon="calendar",
            permission="appointments.manage_appointments",
        )
    ]
