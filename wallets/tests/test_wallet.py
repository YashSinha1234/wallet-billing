from decimal import Decimal

from django.conf import settings
from django.db import IntegrityError, transaction
from rest_framework.test import APIClient, APITestCase

from accounts.models import User
from wallets import services
from wallets.models import LedgerEntry, RechargeTransaction, Wallet

HDR = {"HTTP_X_WEBHOOK_SECRET": settings.MOCK_WEBHOOK_SECRET}


class WalletBasics(APITestCase):
    def setUp(self):
        self.user = User.objects.create_user("asha", password="pw12")
        self.api = APIClient()
        self.api.force_authenticate(self.user)
        self.gateway = APIClient()

    def test_wallet_is_created_with_the_user_and_starts_empty(self):
        res = self.api.get("/api/wallet/")
        self.assertEqual(res.status_code, 200)
        self.assertEqual(Decimal(res.data["balance"]), Decimal("0"))

    def test_debit_cannot_overdraw(self):
        services.credit(self.user.id, "40.00", key="seed")
        with self.assertRaises(services.InsufficientFunds):
            services.debit(self.user.id, "50.00", key="too-much")
        self.assertEqual(Wallet.objects.get(user=self.user).balance, Decimal("40.00"))
        self.assertFalse(LedgerEntry.objects.filter(idempotency_key="too-much").exists())

    def test_database_rejects_a_negative_balance(self):
        with self.assertRaises(IntegrityError), transaction.atomic():
            Wallet.objects.filter(user=self.user).update(balance=Decimal("-1.00"))

    def test_ledger_tracks_balance_after_each_change(self):
        services.credit(self.user.id, "100.00", key="a")
        services.debit(self.user.id, "30.00", key="b")
        rows = list(LedgerEntry.objects.order_by("id").values_list("kind", "amount", "balance_after"))
        self.assertEqual(
            rows,
            [("credit", Decimal("100.00"), Decimal("100.00")), ("debit", Decimal("30.00"), Decimal("70.00"))],
        )
        res = self.api.get("/api/wallet/ledger/")
        self.assertEqual(len(res.data), 2)


class Recharge(APITestCase):
    def setUp(self):
        self.user = User.objects.create_user("asha", password="pw12")
        self.api = APIClient()
        self.api.force_authenticate(self.user)
        self.gateway = APIClient()

    def _initiate(self, amount="100.00"):
        return self.api.post("/api/wallet/recharges/", {"amount": amount}, format="json")

    def _callback(self, ref, status, secret=True):
        extra = HDR if secret else {}
        return self.gateway.post(
            "/api/webhooks/recharge/", {"reference": ref, "status": status}, format="json", **extra
        )

    def test_initiating_does_not_add_money(self):
        res = self._initiate("100.00")
        self.assertEqual(res.status_code, 201)
        self.assertEqual(res.data["status"], "pending")
        self.assertEqual(Wallet.objects.get(user=self.user).balance, 0)

    def test_amount_validation(self):
        for bad in ("0", "-5", "abc", "999999999"):
            self.assertEqual(self._initiate(bad).status_code, 400, bad)

    def test_success_callback_credits_wallet(self):
        ref = self._initiate("120.50").data["reference"]
        res = self._callback(ref, "success")
        self.assertEqual(res.status_code, 200)
        self.assertEqual(Wallet.objects.get(user=self.user).balance, Decimal("120.50"))
        self.assertEqual(RechargeTransaction.objects.get(reference=ref).status, "success")

    def test_many_repeated_callbacks_still_credit_once(self):
        ref = self._initiate("100.00").data["reference"]
        for _ in range(5):
            self.assertEqual(self._callback(ref, "success").status_code, 200)
        self.assertEqual(Wallet.objects.get(user=self.user).balance, Decimal("100.00"))
        self.assertEqual(LedgerEntry.objects.count(), 1)

    def test_failed_callback_credits_nothing(self):
        ref = self._initiate("100.00").data["reference"]
        self.assertEqual(self._callback(ref, "failed").status_code, 200)
        self.assertEqual(RechargeTransaction.objects.get(reference=ref).status, "failed")
        self.assertEqual(Wallet.objects.get(user=self.user).balance, 0)

    def test_gateway_cannot_flip_a_finished_transaction(self):
        ref = self._initiate("100.00").data["reference"]
        self._callback(ref, "failed")
        res = self._callback(ref, "success")
        self.assertEqual(res.status_code, 409)
        self.assertEqual(Wallet.objects.get(user=self.user).balance, 0)

        ref2 = self._initiate("100.00").data["reference"]
        self._callback(ref2, "success")
        self.assertEqual(self._callback(ref2, "failed").status_code, 409)
        self.assertEqual(Wallet.objects.get(user=self.user).balance, Decimal("100.00"))

    def test_callback_needs_the_shared_secret(self):
        ref = self._initiate("100.00").data["reference"]
        res = self._callback(ref, "success", secret=False)
        self.assertEqual(res.status_code, 403)
        self.assertEqual(Wallet.objects.get(user=self.user).balance, 0)

    def test_unknown_reference_is_404(self):
        self.assertEqual(self._callback("rch_nope", "success").status_code, 404)

    def test_callback_rejects_junk_status(self):
        ref = self._initiate("100.00").data["reference"]
        self.assertEqual(self._callback(ref, "pending").status_code, 400)


class AuthFlow(APITestCase):
    def test_register_login_and_use_token(self):
        res = self.client.post(
            "/api/auth/register/", {"username": "asha", "password": "pw12", "role": "USER"}, format="json"
        )
        self.assertEqual(res.status_code, 201)
        self.assertIn("token", res.data)

        login = self.client.post("/api/auth/token/", {"username": "asha", "password": "pw12"}, format="json")
        self.assertEqual(login.status_code, 200)

        self.client.credentials(HTTP_AUTHORIZATION=f"Token {login.data['token']}")
        self.assertEqual(self.client.get("/api/wallet/").status_code, 200)

    def test_provider_must_have_a_rate_and_user_must_not(self):
        r1 = self.client.post(
            "/api/auth/register/", {"username": "p", "password": "pw12", "role": "PROVIDER"}, format="json"
        )
        self.assertEqual(r1.status_code, 400)
        r2 = self.client.post(
            "/api/auth/register/",
            {"username": "u", "password": "pw12", "role": "USER", "rate_per_minute": "10"},
            format="json",
        )
        self.assertEqual(r2.status_code, 400)
        r3 = self.client.post(
            "/api/auth/register/",
            {"username": "p", "password": "pw12", "role": "PROVIDER", "rate_per_minute": "50"},
            format="json",
        )
        self.assertEqual(r3.status_code, 201)
        listing = self.client.get("/api/providers/")
        self.assertEqual(listing.status_code, 401)  # providers list needs a login too
