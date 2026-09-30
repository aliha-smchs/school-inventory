from django.contrib import admin
from django.contrib.auth import views as auth_views
from django.urls import include, path, re_path

from core import views as core_views

urlpatterns = [
    path("", core_views.dashboard, name="dashboard"),
    # Printed on QR labels without a trailing slash, so accept both.
    re_path(r"^t/(?P<tag>[^/]+)/?$", core_views.tag_redirect, name="tag_redirect"),
    path("scan/", core_views.scan, name="scan"),
    path("activity/", core_views.activity, name="activity"),
    path("login/", auth_views.LoginView.as_view(redirect_authenticated_user=True), name="login"),
    path("logout/", auth_views.LogoutView.as_view(), name="logout"),
    path("password/", auth_views.PasswordChangeView.as_view(), name="password_change"),
    path("password/done/", auth_views.PasswordChangeDoneView.as_view(), name="password_change_done"),
    path("", include("inventory.urls")),
    path("", include("circulation.urls")),
    path("stocktakes/", include("stocktake.urls")),
    path("reports/", include("reports.urls")),
    path("import/", include("core.urls")),
    path("admin/", admin.site.urls),
]
