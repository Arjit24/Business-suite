from django import forms
from django.contrib.auth import get_user_model

from contacts import services as contacts
from modules.projects.models import Project, Task, TimeEntry

DATE = forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d")


def _people():
    return get_user_model().objects.filter(is_active=True).order_by("username")


def _open_projects():
    return Project.objects.exclude(status__in=[Project.Status.DONE, Project.Status.CANCELLED])


class ProjectForm(forms.ModelForm):
    class Meta:
        model = Project
        fields = [
            "name",
            "code",
            "contact",
            "status",
            "owner",
            "start_date",
            "due_date",
            "hourly_rate",
            "budget_hours",
            "description",
        ]
        widgets = {
            "start_date": DATE,
            "due_date": DATE,
            "description": forms.Textarea(attrs={"rows": 4}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["contact"].queryset = contacts.search_contacts().order_by("name")
        self.fields["owner"].queryset = _people()


class TaskForm(forms.ModelForm):
    class Meta:
        model = Task
        fields = [
            "project",
            "title",
            "status",
            "priority",
            "assignee",
            "due_date",
            "estimate_hours",
            "description",
        ]
        widgets = {"due_date": DATE, "description": forms.Textarea(attrs={"rows": 4})}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        current = self.instance.project_id if self.instance.pk else None
        found = _open_projects()
        if current:
            found = found | Project.objects.filter(pk=current)
        self.fields["project"].queryset = found.distinct()
        self.fields["assignee"].queryset = _people()


class TimeEntryForm(forms.ModelForm):
    class Meta:
        model = TimeEntry
        fields = ["project", "task", "date", "hours", "billable", "note"]
        widgets = {"date": DATE, "hours": forms.NumberInput(attrs={"step": "0.25", "min": "0"})}
        help_texts = {"hours": "For example 1.5 for an hour and a half."}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        current = self.instance.project_id if self.instance.pk else None
        found = _open_projects()
        if current:
            found = found | Project.objects.filter(pk=current)
        self.fields["project"].queryset = found.distinct()
        self.fields["task"].queryset = Task.objects.filter(
            project__in=self.fields["project"].queryset
        ).select_related("project")
        self.fields["task"].label_from_instance = lambda t: f"{t.project.name}: {t.title}"
        self.fields["task"].required = False

    def clean(self):
        data = super().clean()
        task, project = data.get("task"), data.get("project")
        if task and project and task.project_id != project.pk:
            self.add_error("task", "That task belongs to another project.")
        return data


class TimerForm(forms.Form):
    project = forms.ModelChoiceField(queryset=Project.objects.none())
    task = forms.ModelChoiceField(queryset=Task.objects.none(), required=False)
    note = forms.CharField(max_length=255, required=False)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["project"].queryset = Project.objects.filter(
            status__in=[Project.Status.PLANNED, Project.Status.ACTIVE, Project.Status.ON_HOLD]
        )
        self.fields["task"].queryset = Task.objects.exclude(status=Task.Status.DONE).select_related(
            "project"
        )
        self.fields["task"].label_from_instance = lambda t: f"{t.project.name}: {t.title}"

    def clean(self):
        data = super().clean()
        task, project = data.get("task"), data.get("project")
        if task and project and task.project_id != project.pk:
            self.add_error("task", "That task belongs to another project.")
        return data
