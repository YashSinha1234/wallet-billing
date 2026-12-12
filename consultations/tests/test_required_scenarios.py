"""The six scenarios the assignment brief asks for, one test each (plus a couple of close variants).

Numbers used throughout: provider charges Rs 50 per minute, so the minimum
balance to start a session is 5 x 50 = Rs 250.
"""
from decimal import Decimal

from wallets import services as wallet_services
from wallets.models import LedgerEntry

from .base import BillingTestCase


class RequiredScenarios(BillingTestCase):
    # 1 ---------------------------------------------------------------------
    def test_1_insufficient_balance_blocks_start(self):
        self.fund("200.00")  # less than 5 minutes' worth (250)
        sid = self.new_accepted_session()

        res = self.start(sid)

        self.assertEqual(res.status_code, 400)
        self.assertEqual(res.data["code"], "insufficient_balance")
        self.assertIn("250.00", res.data["detail"])
        # nothing moved
        self.assertEqual(self.balance(), Decimal("200.00"))
        got = self.user_api.get(f"/api/sessions/{sid}/").data
        self.assertEqual(got["status"], "accepted_by_provider")
        self.assertEqual(self.debits(), 0)

    def test_1b_exactly_five_minutes_of_balance_is_enough(self):
        self.fund("250.00")
        sid = self.new_accepted_session()
        res = self.start(sid)
        self.assertEqual(res.status_code, 200, res.data)
        self.assertEqual(res.data["status"], "in_progress")

    # 2 ---------------------------------------------------------------------
    def test_2_happy_path(self):
        self.fund("500.00")
        self.assertEqual(self.balance(), Decimal("500.00"))

        created = self.user_api.post("/api/sessions/", {}, format="json")
        self.assertEqual(created.status_code, 201)
        sid = created.data["id"]
        self.assertEqual(created.data["status"], "unassigned")

        assigned = self.user_api.post(
            f"/api/sessions/{sid}/assign/", {"provider_id": self.provider.id}, format="json"
        )
        self.assertEqual(assigned.data["status"], "assigned")

        accepted = self.provider_api.post(f"/api/sessions/{sid}/accept/")
        self.assertEqual(accepted.data["status"], "accepted_by_provider")

        started = self.start(sid)
        self.assertEqual(started.data["status"], "in_progress")
        self.assertEqual(started.data["billed_minutes"], 1)  # minute 1 is paid on start
        self.assertEqual(self.balance(), Decimal("450.00"))

        # two minutes into the call
        self.advance(120)
        billed = self.bill(sid)
        self.assertEqual(billed.status_code, 200)
        self.assertEqual(billed.data["billed_minutes"], 2)
        self.assertEqual(self.balance(), Decimal("400.00"))

        ended = self.end(sid)
        self.assertEqual(ended.status_code, 200)
        self.assertEqual(ended.data["status"], "completed")
        self.assertEqual(ended.data["ended_by"], "user")
        self.assertEqual(ended.data["billed_minutes"], 2)
        self.assertEqual(Decimal(ended.data["total_billed"]), Decimal("100.00"))
        self.assertEqual(ended.data["talk_seconds"], 120)

        # wallet: 500 - 2 x 50, and the ledger agrees
        self.assertEqual(self.balance(), Decimal("400.00"))
        self.assertEqual(self.debits(), 2)

    # 3 ---------------------------------------------------------------------
    def test_3_balance_runs_out_mid_session(self):
        self.fund("260.00")  # enough to start (250) but only 5 whole minutes
        sid = self.new_accepted_session()
        self.start(sid)
        self.assertEqual(self.balance(), Decimal("210.00"))

        # Let the call run well past what the wallet can pay for.
        self.advance(400)
        res = self.bill(sid)

        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.data["status"], "completed")
        self.assertEqual(res.data["ended_by"], "system")
        self.assertEqual(res.data["end_reason"], "insufficient_balance")
        self.assertEqual(res.data["ended_summary"], "system : Insufficient Balance")
        # 5 minutes were paid for (260 -> 10); the 6th couldn't be.
        self.assertEqual(res.data["billed_minutes"], 5)
        self.assertEqual(res.data["talk_seconds"], 300)
        self.assertEqual(self.balance(), Decimal("10.00"))  # not negative, not touched further

        # and a later billing run can't resurrect or overcharge it
        again = self.bill(sid)
        self.assertEqual(again.status_code, 400)
        self.assertEqual(self.balance(), Decimal("10.00"))

    def test_3b_spec_example_balance_40_rate_50(self):
        """Wallet has Rs 40, next minute costs Rs 50 -> session ends, wallet stays Rs 40."""
        self.fund("250.00")
        sid = self.new_accepted_session()
        self.start(sid)  # wallet now 200
        # simulate other spending until only Rs 40 is left
        wallet_services.debit(self.user.id, "160.00", key="test:drain", description="drain")
        self.assertEqual(self.balance(), Decimal("40.00"))

        self.advance(61)  # minute 2 is now due
        res = self.bill(sid)

        self.assertEqual(res.data["status"], "completed")
        self.assertEqual(res.data["ended_summary"], "system : Insufficient Balance")
        self.assertEqual(self.balance(), Decimal("40.00"))
        self.assertEqual(res.data["billed_minutes"], 1)

    # 4 ---------------------------------------------------------------------
    def test_4_invalid_state_transition_returns_400(self):
        self.fund("500.00")
        sid = self.new_accepted_session()

        # ending a session that never started
        res = self.end(sid)
        self.assertEqual(res.status_code, 400)
        self.assertEqual(res.data["code"], "invalid_transition")
        self.assertIn("accepted_by_provider", res.data["detail"])
        self.assertIn("in_progress", res.data["detail"])

        # and nothing was charged
        self.assertEqual(self.balance(), Decimal("500.00"))

    # 5 ---------------------------------------------------------------------
    def test_5_duplicate_recharge_callback_credits_once(self):
        created = self.user_api.post("/api/wallet/recharges/", {"amount": "300.00"}, format="json")
        ref = created.data["reference"]
        self.assertEqual(created.data["status"], "pending")
        self.assertEqual(self.balance(), Decimal("0.00"))

        from django.conf import settings
        from rest_framework.test import APIClient

        gateway = APIClient()
        payload = {"reference": ref, "status": "success"}
        hdr = {"HTTP_X_WEBHOOK_SECRET": settings.MOCK_WEBHOOK_SECRET}

        first = gateway.post("/api/webhooks/recharge/", payload, format="json", **hdr)
        second = gateway.post("/api/webhooks/recharge/", payload, format="json", **hdr)

        self.assertEqual(first.status_code, 200)
        self.assertEqual(second.status_code, 200)  # retries are fine, they just do nothing
        self.assertTrue(first.data["credited"])
        self.assertFalse(second.data["credited"])
        self.assertEqual(self.balance(), Decimal("300.00"))
        self.assertEqual(LedgerEntry.objects.filter(idempotency_key=f"recharge:{ref}").count(), 1)

    # 6 ---------------------------------------------------------------------
    def test_6_duplicate_billing_never_double_charges(self):
        self.fund("500.00")
        sid = self.new_accepted_session()
        self.start(sid)  # minute 1 paid -> 450

        self.advance(60)  # exactly one minute elapsed; still minute 1
        for _ in range(3):
            self.bill(sid)
        self.assertEqual(self.balance(), Decimal("450.00"))
        self.assertEqual(self.debits(), 1)

        self.advance(1)  # minute 2 begins
        for _ in range(3):
            res = self.bill(sid)
        self.assertEqual(res.data["billed_minutes"], 2)
        self.assertEqual(self.balance(), Decimal("400.00"))
        self.assertEqual(self.debits(), 2)

        # Even if the counter were somehow stale, the ledger key blocks a second charge.
        key = f"session:{sid}:minute:2"
        _, created = wallet_services.debit(self.user.id, "50.00", key=key)
        self.assertFalse(created)
        self.assertEqual(self.balance(), Decimal("400.00"))
