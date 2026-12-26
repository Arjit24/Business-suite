from django.contrib import admin
from django.contrib.auth.views import LogoutView
from django.urls import include, path

from core import account_link_views, account_views, logo, team_views, update_views
from core import views as core_views
from core.modules import module_urlpatterns
from dbaudit import views as dbaudit_views
from guide import views as guide_views
from suite import views

urlpatterns = [
    path("", core_views.home, name="home"),
    path("dashboard/panels/", core_views.dashboard_panels, name="dashboard_panels"),
    path("guide/", guide_views.page, name="guide"),
    path("guide/card/", guide_views.card, name="guide_card"),
    path("guide/hide/", guide_views.hide, name="guide_hide"),
    path("guide/show/", guide_views.show, name="guide_show"),
    path("accounts/login/", core_views.LoginView.as_view(), name="login"),
    path("accounts/logout/", LogoutView.as_view(), name="logout"),
    path("accounts/two-step/", core_views.two_factor_step, name="two_factor"),
    path("accounts/member/", account_link_views.member, name="account_member"),
    path("accounts/check/", account_link_views.check, name="account_check"),
    path("settings/security/", core_views.security, name="security"),
    path("settings/password/", account_views.password_change, name="password_change"),
    path("settings/unlock/", account_views.unlock, name="unlock"),
    path("settings/users/", account_views.users, name="users"),
    path("settings/users/new/", account_views.user_add, name="user_add"),
    path("settings/users/invite/", account_views.team_invite, name="team_invite"),
    path(
        "settings/users/invite/<uuid:pk>/cancel/",
        account_views.team_invite_cancel,
        name="team_invite_cancel",
    ),
    path("settings/users/<uuid:pk>/", account_views.user_edit, name="user_edit"),
    path(
        "settings/users/business-number/",
        account_views.business_number,
        name="orvel_business_number",
    ),
    path(
        "settings/users/website-password/",
        account_views.website_password,
        name="orvel_website_password",
    ),
    path("accounts/password/forgot/", account_views.password_forgot, name="password_forgot"),
    path(
        "accounts/password/reset/<uidb64>/<token>/",
        account_views.PasswordResetConfirmView.as_view(),
        name="password_reset_confirm",
    ),
    path("accounts/password/recover/", account_views.password_recover, name="password_recover"),
    path("settings/updates/", update_views.updates_page, name="updates"),
    path("settings/email/", core_views.email_settings, name="email_settings"),
    path("settings/team/", team_views.team_setup, name="team_setup"),
    path("settings/team/neon/", team_views.neon_guide, name="team_neon"),
    path("setup/", core_views.setup_wizard, name="setup"),
    path("settings/business/", core_views.business_profile, name="business_profile"),
    path("logo/", logo.view, name="business_logo"),
    path("settings/modules/", core_views.module_settings, name="module_settings"),
    path("settings/audit/", core_views.audit_log, name="audit_log"),
    path("settings/audit/database/", dbaudit_views.changes, name="db_changes"),
    path("settings/backup/", core_views.backup_page, name="backup"),
    path("settings/backup/files/<str:name>", core_views.backup_file, name="backup_file"),
    path("", include("filestore.urls")),  # /media/… and /settings/files/
    path("healthz", views.healthz, name="healthz"),
    path("admin/", admin.site.urls),
    *module_urlpatterns(),  # /<module key>/…, e.g. /crm/
]

# In team mode, a dropped database shows "Can't reach your database" and retries.
handler500 = "core.team_views.server_error"
