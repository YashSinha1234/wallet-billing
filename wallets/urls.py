from django.urls import path

from . import views

urlpatterns = [
    path("wallet/", views.WalletView.as_view(), name="wallet"),
    path("wallet/ledger/", views.LedgerView.as_view(), name="wallet-ledger"),
    path("wallet/recharges/", views.RechargeListCreateView.as_view(), name="recharges"),
    path("webhooks/recharge/", views.RechargeCallbackView.as_view(), name="recharge-callback"),
]
