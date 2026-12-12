"""Extra coverage around the lifecycle, roles and the one-active-session rule."""
from decimal import Decimal

from django.db import IntegrityError, transaction

from accounts.models import User
from consultations.models import Session

from .base import BillingTestCase


class TransitionRules(BillingTestCase):
    def test_every_action_rejects_the_wrong_state(self):
        # fresh, unassigned session
        sid = self.user_api.post("/api/sessions/", {}, format="json").data["id"]
        for action in ("start", "end", "bill"):
            res = self.user_api.post(f"/api/sessions/{sid}/{action}/")
            self.assertEqual(res.status_code, 400, action)
            self.assertEqual(res.data["code"], "invalid_transition", action)

        # assigned but not accepted: can't start
        self.user_api.post(f"/api/sessions/{sid}/assign/", {"provider_id": self.provider.id}, format="json")
        self.assertEqual(self.start(sid).status_code, 400)
        # assigning twice is also invalid
        again = self.user_api.post(f"/api/sessions/{sid}/assign/", {"provider_id": self.provider.id}, format="json")
        self.assertEqual(again.status_code, 400)

        # accept twice
        self.provider_api.post(f"/api/sessions/{sid}/accept/")
        twice = self.provider_api.post(f"/api/sessions/{sid}/accept/")
        self.assertEqual(twice.status_code, 400)

    def test_cannot_do_anything_to_a_completed_session(self):
        self.fund("500.00")
        sid = self.new_accepted_session()
        self.start(sid)
        self.end(sid)
        for action in ("start", "end", "bill", "cancel"):
            res = self.user_api.post(f"/api/sessions/{sid}/{action}/")
            self.assertEqual(res.status_code, 400, action)

    def test_provider_can_end_the_session(self):
        self.fund("500.00")
        sid = self.new_accepted_session()
        self.start(sid)
        self.advance(30)
        res = self.end(sid, api=self.provider_api)
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.data["ended_by"], "provider")
        self.assertEqual(res.data["billed_minutes"], 1)  # 30s is still one (started) minute
        self.assertEqual(self.balance(), Decimal("450.00"))

    def test_partial_minute_is_charged_as_a_full_minute(self):
        self.fund("500.00")
        sid = self.new_accepted_session()
        self.start(sid)
        self.advance(121)  # 2m01s -> 3 minutes
        res = self.end(sid)
        self.assertEqual(res.data["billed_minutes"], 3)
        self.assertEqual(self.balance(), Decimal("350.00"))

    def test_late_billing_catches_up_all_missed_minutes(self):
        self.fund("1000.00")
        sid = self.new_accepted_session()
        self.start(sid)
        self.advance(60 * 4)  # nobody called bill for four minutes
        res = self.bill(sid)
        self.assertEqual(res.data["billed_minutes"], 4)
        self.assertEqual(self.balance(), Decimal("800.00"))

    def test_user_ending_late_still_pays_only_for_what_wallet_covers(self):
        self.fund("260.00")
        sid = self.new_accepted_session()
        self.start(sid)
        self.advance(60 * 30)  # long gone past the balance
        res = self.end(sid)  # user hits end after the money ran out
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.data["ended_by"], "system")
        self.assertEqual(res.data["billed_minutes"], 5)
        self.assertEqual(self.balance(), Decimal("10.00"))

    def test_cancel_and_reject(self):
        sid = self.user_api.post("/api/sessions/", {}, format="json").data["id"]
        self.user_api.post(f"/api/sessions/{sid}/assign/", {"provider_id": self.provider.id}, format="json")

        rejected = self.provider_api.post(f"/api/sessions/{sid}/reject/")
        self.assertEqual(rejected.data["status"], "unassigned")
        self.assertIsNone(rejected.data["provider"])

        cancelled = self.user_api.post(f"/api/sessions/{sid}/cancel/")
        self.assertEqual(cancelled.data["status"], "cancelled")
        self.assertEqual(self.user_api.post(f"/api/sessions/{sid}/cancel/").status_code, 400)

    def test_cannot_cancel_once_in_progress(self):
        self.fund("500.00")
        sid = self.new_accepted_session()
        self.start(sid)
        res = self.user_api.post(f"/api/sessions/{sid}/cancel/")
        self.assertEqual(res.status_code, 400)


class OneActiveSession(BillingTestCase):
    def test_second_session_cannot_start_while_one_is_running(self):
        self.fund("1000.00")
        first = self.new_accepted_session()
        second = self.new_accepted_session()

        self.assertEqual(self.start(first).status_code, 200)
        res = self.start(second)
        self.assertEqual(res.status_code, 400)
        self.assertEqual(res.data["code"], "active_session_exists")
        self.assertEqual(self.balance(), Decimal("950.00"))  # only first session's minute 1

        # once the first ends, the second can go
        self.end(first)
        self.assertEqual(self.start(second).status_code, 200)

    def test_database_itself_refuses_two_in_progress_sessions_for_one_user(self):
        a = Session.objects.create(user=self.user, provider=self.provider, status="in_progress")
        with self.assertRaises(IntegrityError), transaction.atomic():
            Session.objects.create(user=self.user, provider=self.provider, status="in_progress")
        self.assertEqual(Session.objects.filter(status="in_progress").count(), 1)
        self.assertIsNotNone(a.pk)


class RateIsFrozen(BillingTestCase):
    def test_provider_changing_rate_mid_session_does_not_affect_it(self):
        self.fund("1000.00")
        sid = self.new_accepted_session()
        started = self.start(sid)
        self.assertEqual(Decimal(started.data["rate_per_minute"]), Decimal("50.00"))

        self.provider.rate_per_minute = Decimal("500.00")
        self.provider.save()

        self.advance(120)
        res = self.bill(sid)
        self.assertEqual(res.data["billed_minutes"], 2)
        self.assertEqual(Decimal(res.data["total_billed"]), Decimal("100.00"))
        self.assertEqual(self.balance(), Decimal("900.00"))


class RolesAndVisibility(BillingTestCase):
    def test_provider_cannot_book_sessions(self):
        res = self.provider_api.post("/api/sessions/", {}, format="json")
        self.assertEqual(res.status_code, 403)

    def test_user_cannot_accept_their_own_session(self):
        sid = self.user_api.post("/api/sessions/", {}, format="json").data["id"]
        self.user_api.post(f"/api/sessions/{sid}/assign/", {"provider_id": self.provider.id}, format="json")
        res = self.user_api.post(f"/api/sessions/{sid}/accept/")
        self.assertEqual(res.status_code, 403)

    def test_a_different_provider_cannot_accept(self):
        other = User.objects.create_user("dr_other", password="pw12", role="PROVIDER", rate_per_minute="10.00")
        sid = self.user_api.post("/api/sessions/", {}, format="json").data["id"]
        self.user_api.post(f"/api/sessions/{sid}/assign/", {"provider_id": self.provider.id}, format="json")
        res = self._client_for(other).post(f"/api/sessions/{sid}/accept/")
        self.assertEqual(res.status_code, 404)  # not even visible to them

    def test_strangers_cannot_see_or_touch_a_session(self):
        stranger = User.objects.create_user("eve", password="pw12")
        sid = self.user_api.post("/api/sessions/", {}, format="json").data["id"]
        api = self._client_for(stranger)
        self.assertEqual(api.get(f"/api/sessions/{sid}/").status_code, 404)
        self.assertEqual(api.post(f"/api/sessions/{sid}/cancel/").status_code, 404)
        self.assertEqual(api.get("/api/sessions/").data, [])

    def test_provider_cannot_start_the_session(self):
        self.fund("500.00")
        sid = self.new_accepted_session()
        res = self.provider_api.post(f"/api/sessions/{sid}/start/")
        self.assertEqual(res.status_code, 403)

    def test_assigning_a_non_provider_is_a_400(self):
        sid = self.user_api.post("/api/sessions/", {}, format="json").data["id"]
        res = self.user_api.post(f"/api/sessions/{sid}/assign/", {"provider_id": self.user.id}, format="json")
        self.assertEqual(res.status_code, 400)

    def test_requests_need_a_token(self):
        from rest_framework.test import APIClient

        self.assertEqual(APIClient().get("/api/sessions/").status_code, 401)

    def test_create_with_provider_id_assigns_in_one_call(self):
        res = self.user_api.post("/api/sessions/", {"provider_id": self.provider.id}, format="json")
        self.assertEqual(res.status_code, 201)
        self.assertEqual(res.data["status"], "assigned")
        self.assertEqual(res.data["provider"], "dr_rao")
