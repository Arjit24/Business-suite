from django.urls import path

from modules.crm import views

app_name = "crm"

urlpatterns = [
    path("", views.board, name="index"),
    path("board/", views.board, name="board"),
    path("funnel/", views.funnel, name="funnel"),
    path("deals/", views.deal_list, name="deals"),
    path("deals/new/", views.deal_edit, name="deal_create"),
    path("deals/<uuid:pk>/", views.deal_detail, name="deal"),
    path("deals/<uuid:pk>/edit/", views.deal_edit, name="deal_edit"),
    path("deals/<uuid:pk>/move/", views.deal_move, name="deal_move"),
    path("deals/<uuid:pk>/quote/", views.deal_quote, name="deal_quote"),
    path("deals/<uuid:pk>/delete/", views.deal_delete, name="deal_delete"),
    path("leads/", views.lead_list, name="leads"),
    path("leads/new/", views.lead_create, name="lead_create"),
    path("follow-ups/", views.follow_up_list, name="follow_ups"),
    path("activities/new/", views.activity_edit, name="activity_create"),
    path("activities/<uuid:pk>/", views.activity_edit, name="activity_edit"),
    path("activities/<uuid:pk>/done/", views.activity_done, name="activity_done"),
    path("activities/<uuid:pk>/delete/", views.activity_delete, name="activity_delete"),
    path("stages/", views.stage_list, name="stages"),
    path("stages/new/", views.stage_edit, name="stage_create"),
    path("stages/<uuid:pk>/", views.stage_edit, name="stage_edit"),
    path("stages/<uuid:pk>/delete/", views.stage_delete, name="stage_delete"),
]
