from django.urls import path

from .views import ProviderListView, RegisterView

urlpatterns = [
    path("auth/register/", RegisterView.as_view(), name="register"),
    path("providers/", ProviderListView.as_view(), name="providers"),
]
