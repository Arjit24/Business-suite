"""Projects' steps in the getting-started guide (the "guide.steps" hook)."""

from core.hooks import GuideStep


def steps():
    from modules.projects.models import Project

    return [
        GuideStep(
            key="projects.first",
            title="Start a project",
            text="Add its tasks and log time against it; billable hours go on an invoice.",
            url_name="projects:project_create",
            action="New project",
            done=lambda: Project.objects.exists(),
            order=65,
            icon="folder-kanban",
            permission="projects.manage_projects",
        )
    ]
