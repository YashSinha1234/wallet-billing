from datetime import datetime, timezone
from decimal import Decimal
from unittest import mock

from django.conf import settings
from rest_framework.test import APIClient, APITestCase

from accounts.models import User
from wallets.models import LedgerEntry, Wallet


class BillingTestCase(APITestCase):
    """Shared setup: one user, one provider (Rs 50/min) and a controllable clock."""

    RATE = Decimal("50.00")

    def setUp(self):
        self.now = datetime(2026, 1, 1, 10, 0, 0, tzinfo=timezone.utc)
        patcher = mock.patch("consultations.clock.now", side_effect=lambda: self.now)
        patcher.start()
        self.addCleanup(patcher.stop)

        self.user = User.objects.create_user("asha", password="pw12", role=User.Role.USER)
        self.provider = User.objects.create_user(
            "dr_rao", password="pw12", role=User.Role.PROVIDER, rate_per_minute=self.RATE
        )
        self.user_api = self._client_for(self.user)
        self.provider_api = self._client_for(self.provider)

    # -- helpers --

    def _client_for(self, user):
        client = APIClient()
        client.force_authenticate(user)
        return client

    def advance(self, seconds):
        from datetime import timedelta

        self.now += timedelta(seconds=seconds)

    def balance(self, user=None):
        return Wallet.objects.get(user=user or self.user).balance

    def debits(self, user=None):
        return LedgerEntry.objects.filter(
            wallet__user=user or self.user, kind=LedgerEntry.Kind.DEBIT
        ).count()

    def fund(self, amount, user_api=None, user=None):
        """Recharge through the real API: initiate, then fire the gateway callback."""
        api = user_api or self.user_api
        created = api.post("/api/wallet/recharges/", {"amount": str(amount)}, format="json")
        assert created.status_code == 201, created.data
        cb = APIClient().post(
            "/api/webhooks/recharge/",
            {"reference": created.data["reference"], "status": "success"},
            format="json",
            HTTP_X_WEBHOOK_SECRET=settings.MOCK_WEBHOOK_SECRET,
        )
        assert cb.status_code == 200, cb.data
        return created.data["reference"]

    def new_accepted_session(self, user_api=None, provider_api=None, provider=None):
        user_api = user_api or self.user_api
        provider_api = provider_api or self.provider_api
        provider = provider or self.provider
        created = user_api.post("/api/sessions/", {}, format="json")
        assert created.status_code == 201, created.data
        sid = created.data["id"]
        assigned = user_api.post(f"/api/sessions/{sid}/assign/", {"provider_id": provider.id}, format="json")
        assert assigned.status_code == 200, assigned.data
        accepted = provider_api.post(f"/api/sessions/{sid}/accept/")
        assert accepted.status_code == 200, accepted.data
        return sid

    def start(self, sid, user_api=None):
        return (user_api or self.user_api).post(f"/api/sessions/{sid}/start/")

    def bill(self, sid, user_api=None):
        return (user_api or self.user_api).post(f"/api/sessions/{sid}/bill/")

    def end(self, sid, api=None):
        return (api or self.user_api).post(f"/api/sessions/{sid}/end/")
