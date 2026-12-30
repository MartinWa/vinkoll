from django.contrib.auth.views import LogoutView, PasswordChangeView
from django.urls import include, path

from api.core import api as vinkoll_api
from api.core import api_not_found, api_root
from core.views import ThrottledLoginView, health

urlpatterns = [
    path("accounts/login/", ThrottledLoginView.as_view(), name="login"),
    path("accounts/logout/", LogoutView.as_view(), name="logout"),
    path(
        "accounts/password/",
        PasswordChangeView.as_view(
            template_name="registration/password_change_form.html", success_url="/settings/"
        ),
        name="password_change",
    ),
    path("healthz/", health, name="health"),
    path("api/v1/", api_root),
    path("api/v1/", vinkoll_api.urls),
    path("api", api_not_found),
    path("api/<path:unmatched>", api_not_found),
    path("", include("cellar.urls")),
]
