from django.urls import path

from modules.projects import views

app_name = "projects"

urlpatterns = [
    path("", views.project_list, name="index"),
    path("new/", views.project_edit, name="project_create"),
    path("<uuid:pk>/", views.project_detail, name="project"),
    path("<uuid:pk>/edit/", views.project_edit, name="project_edit"),
    path("<uuid:pk>/delete/", views.project_delete, name="project_delete"),
    path("<uuid:pk>/invoice/", views.project_invoice, name="project_invoice"),
    path("tasks/", views.task_board, name="board"),
    path("tasks/mine/", views.my_tasks, name="my_tasks"),
    path("tasks/new/", views.task_edit, name="task_create"),
    path("tasks/<uuid:pk>/", views.task_detail, name="task"),
    path("tasks/<uuid:pk>/edit/", views.task_edit, name="task_edit"),
    path("tasks/<uuid:pk>/move/", views.task_move, name="task_move"),
    path("tasks/<uuid:pk>/delete/", views.task_delete, name="task_delete"),
    path("time/", views.timesheet, name="timesheet"),
    path("time/new/", views.time_edit, name="time_create"),
    path("time/<uuid:pk>/", views.time_edit, name="time_edit"),
    path("time/<uuid:pk>/delete/", views.time_delete, name="time_delete"),
    path("timer/start/", views.timer_start, name="timer_start"),
    path("timer/stop/", views.timer_stop, name="timer_stop"),
]
