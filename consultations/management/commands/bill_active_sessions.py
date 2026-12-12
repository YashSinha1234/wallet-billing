from django.core.management.base import BaseCommand

from consultations import services
from consultations.models import Session


class Command(BaseCommand):
    help = (
        "Charge every in-progress session for the minutes that are due, and end the ones "
        "whose wallet can't cover the next minute. Run it from cron every 10-30 seconds, "
        "or with --loop. Running it twice never double charges."
    )

    def add_arguments(self, parser):
        parser.add_argument("--loop", type=int, metavar="SECONDS", help="Keep running, sleeping this long between passes.")

    def handle(self, *args, **options):
        import time

        while True:
            self.run_once()
            if not options["loop"]:
                break
            time.sleep(options["loop"])

    def run_once(self):
        ids = list(Session.objects.filter(status=Session.Status.IN_PROGRESS).values_list("id", flat=True))
        ended = 0
        for session_id in ids:
            try:
                session = services.bill_session(session_id)
            except Exception as exc:  # one bad session must not stop the rest
                self.stderr.write(f"session {session_id}: {exc}")
                continue
            if session.status == Session.Status.COMPLETED:
                ended += 1
        self.stdout.write(f"checked {len(ids)} session(s), ended {ended} for insufficient balance")
