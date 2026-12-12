from django.urls import include, path
from rest_framework.authtoken.views import obtain_auth_token

urlpatterns = [
    path("api/auth/token/", obtain_auth_token, name="token"),
    path("api/", include("accounts.urls")),
    path("api/", include("wallets.urls")),
    path("api/", include("consultations.urls")),
]
