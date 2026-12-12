from decimal import Decimal
from io import StringIO

from django.core.management import call_command

from .base import BillingTestCase


class BillActiveSessionsCommand(BillingTestCase):
    def run_cmd(self):
        out = StringIO()
        call_command("bill_active_sessions", stdout=out)
        return out.getvalue()

    def test_command_bills_due_minutes_and_is_safe_to_repeat(self):
        self.fund("1000.00")
        sid = self.new_accepted_session()
        self.start(sid)
        self.advance(150)  # in minute 3

        self.run_cmd()
        self.run_cmd()
        self.run_cmd()

        self.assertEqual(self.balance(), Decimal("850.00"))  # 3 x 50 once, not three times
        self.assertEqual(self.debits(), 3)

    def test_command_ends_sessions_that_ran_out_of_money(self):
        self.fund("250.00")
        sid = self.new_accepted_session()
        self.start(sid)
        self.advance(60 * 10)

        out = self.run_cmd()

        self.assertIn("ended 1", out)
        got = self.user_api.get(f"/api/sessions/{sid}/").data
        self.assertEqual(got["status"], "completed")
        self.assertEqual(got["ended_summary"], "system : Insufficient Balance")
        self.assertEqual(self.balance(), Decimal("0.00"))
