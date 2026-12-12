"""Walk through the whole system in the terminal, in about a minute.

    python demo.py            # paced, good for screen recording
    python demo.py --fast     # no pauses

It runs against a throwaway database (your db.sqlite3 is not touched) and moves a
fake clock forward, so the "minutes" pass instantly instead of in real time.
"""
import argparse
import os
import sys
import time
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from unittest import mock

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")

import django  # noqa: E402

django.setup()

import logging  # noqa: E402

logging.disable(logging.CRITICAL)  # hide Django's "Bad Request" log lines

from django.conf import settings  # noqa: E402
from django.db import connection  # noqa: E402
from django.test.utils import setup_test_environment  # noqa: E402
from rest_framework.test import APIClient  # noqa: E402

BOLD, CYAN, GREEN, RED, DIM, END = "\033[1m", "\033[96m", "\033[92m", "\033[91m", "\033[2m", "\033[0m"
PAUSE = 1.0
clock = {"now": datetime(2026, 12, 12, 10, 0, 0, tzinfo=timezone.utc)}


def say(text="", colour=""):
    print(f"{colour}{text}{END}")
    time.sleep(PAUSE / 4)


def title(text):
    time.sleep(PAUSE)
    print()
    say("=" * 70, DIM)
    say(text, BOLD + CYAN)
    say("=" * 70, DIM)


def call(client, method, path, data=None, **extra):
    shown = f"{method.upper()} {path}" + (f"  {data}" if data else "")
    say(f"> {shown}", DIM)
    res = getattr(client, method)(path, data, format="json", **extra) if data is not None else getattr(client, method)(path, **extra)
    colour = GREEN if res.status_code < 400 else RED
    say(f"  HTTP {res.status_code}  {summarise(res.data)}", colour)
    time.sleep(PAUSE)
    return res


def summarise(d):
    if isinstance(d, dict):
        keep = ["detail", "code", "status", "balance", "credited", "billed_minutes", "total_billed",
                "ended_summary", "talk_seconds", "rate_per_minute"]
        return {k: (str(d[k]) if not isinstance(d[k], (bool, int, type(None))) else d[k]) for k in keep if k in d}
    return d


def advance(seconds):
    clock["now"] += timedelta(seconds=seconds)
    say(f"  ... {seconds} seconds pass ...", DIM)


def fund(client, amount):
    created = client.post("/api/wallet/recharges/", {"amount": str(amount)}, format="json")
    ref = created.data["reference"]
    gateway = APIClient()
    hdr = {"HTTP_X_WEBHOOK_SECRET": settings.MOCK_WEBHOOK_SECRET}
    gateway.post("/api/webhooks/recharge/", {"reference": ref, "status": "success"}, format="json", **hdr)
    return ref


def booked_session(user_api, provider_api, provider_id):
    sid = user_api.post("/api/sessions/", {"provider_id": provider_id}, format="json").data["id"]
    provider_api.post(f"/api/sessions/{sid}/accept/")
    return sid


def main():
    from accounts.models import User

    global PAUSE
    parser = argparse.ArgumentParser()
    parser.add_argument("--fast", action="store_true")
    if parser.parse_args().fast:
        PAUSE = 0.0

    setup_test_environment()
    old_db = connection.creation.create_test_db(verbosity=0)
    patcher = mock.patch("consultations.clock.now", side_effect=lambda: clock["now"])
    patcher.start()
    try:
        asha = User.objects.create_user("asha", password="x", role="USER")
        rao = User.objects.create_user("dr_rao", password="x", role="PROVIDER", rate_per_minute=Decimal("50"))
        u, p = APIClient(), APIClient()
        u.force_authenticate(asha)
        p.force_authenticate(rao)

        title("1. Recharge Rs 200, and a gateway that calls back twice")
        created = call(u, "post", "/api/wallet/recharges/", {"amount": "200"})
        ref = created.data["reference"]
        gateway = APIClient()
        hdr = {"HTTP_X_WEBHOOK_SECRET": settings.MOCK_WEBHOOK_SECRET}
        for n in (1, 2):
            say(f"  gateway callback #{n} for {ref}")
            call(gateway, "post", "/api/webhooks/recharge/", {"reference": ref, "status": "success"}, **hdr)
        call(u, "get", "/api/wallet/")
        say("  Credited once, even though the callback arrived twice.", GREEN)

        title("2. Not enough balance to start (needs 5 x Rs 50 = Rs 250, wallet has Rs 200)")
        sid = booked_session(u, p, rao.id)
        call(u, "post", f"/api/sessions/{sid}/start/")

        title("3. Invalid transition: ending a session that never started")
        call(u, "post", f"/api/sessions/{sid}/end/")

        title("4. Happy path: top up, start, 2 minutes of billing, end")
        fund(u, 300)
        call(u, "get", "/api/wallet/")
        call(u, "post", f"/api/sessions/{sid}/start/")
        advance(120)
        call(u, "post", f"/api/sessions/{sid}/bill/")
        say("  Billing the same minute again must not charge twice:", DIM)
        call(u, "post", f"/api/sessions/{sid}/bill/")
        call(u, "post", f"/api/sessions/{sid}/end/")
        call(u, "get", "/api/wallet/")
        say("  500 - 2 minutes x Rs 50 = 400", GREEN)

        title("5. Wallet runs out during a session")
        say("  Draining the wallet so only Rs 260 is left (5 whole minutes)...", DIM)
        from wallets import services

        bal = u.get("/api/wallet/").data["balance"]
        services.debit(asha.id, Decimal(bal) - Decimal("260"), key="demo:drain")
        sid2 = booked_session(u, p, rao.id)
        call(u, "post", f"/api/sessions/{sid2}/start/")
        advance(400)
        res = call(u, "post", f"/api/sessions/{sid2}/bill/")
        say(f"  Ended by: {res.data['ended_summary']}", BOLD + GREEN)
        call(u, "get", "/api/wallet/")
        say("  Wallet never went negative.", GREEN)

        title("Ledger (every credit and debit)")
        for e in u.get("/api/wallet/ledger/").data:
            say(f"  {e['kind']:<6} {e['amount']:>8}  balance {e['balance_after']:>8}  {e['idempotency_key']}")
        print()
    finally:
        patcher.stop()
        connection.creation.destroy_test_db(old_db, verbosity=0)


if __name__ == "__main__":
    sys.exit(main())
