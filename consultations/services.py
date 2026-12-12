"""Session lifecycle and billing.

Every public function here:
  * runs inside one DB transaction,
  * locks the session row first (and the wallet row second, via wallets.services),
    always in that order so two requests can't deadlock each other,
  * checks permissions, then state, then does the work.

Billing model
-------------
Minutes are paid *when they begin*. The first minute is charged the moment the
session starts, minute 2 as soon as the call passes the 60 second mark, and so on.
So a call that lasts 2m10s costs 3 minutes, and one that lasts exactly 2m00s costs 2.
`billable_minutes(elapsed) = max(1, ceil(elapsed / 60))`.

Each minute has its own ledger key (`session:<id>:minute:<n>`), and the session
keeps a `billed_minutes` counter, so running billing again for a minute that was
already paid is a no-op.

If the next minute can't be paid, the session is ended by the system. Its end
time is set to the moment the paid-for time ran out (start + billed_minutes * 60),
not the moment someone happened to notice, so talk time stays honest even if the
billing job runs late.
"""
import math
from datetime import timedelta

from django.conf import settings
from django.db import IntegrityError, transaction
from rest_framework.exceptions import NotFound, PermissionDenied

from accounts.models import User
from common.exceptions import (
    ActiveSessionExists,
    DomainError,
    InsufficientBalance,
    InvalidTransition,
)
from wallets import services as wallet_services

from . import clock
from .models import Session

S = Session.Status

# action -> statuses it may be applied from
TRANSITIONS = {
    "assign": {S.UNASSIGNED},
    "reject": {S.ASSIGNED},
    "accept": {S.ASSIGNED},
    "start": {S.ACCEPTED},
    "end": {S.IN_PROGRESS},
    "bill": {S.IN_PROGRESS},
    "cancel": {S.UNASSIGNED, S.ASSIGNED, S.ACCEPTED},
}


# ---- helpers ---------------------------------------------------------------


def _lock(session_id):
    try:
        return Session.objects.select_for_update().get(pk=session_id)
    except Session.DoesNotExist:
        raise NotFound("Session not found.")


def _require_state(session, action):
    allowed = TRANSITIONS[action]
    if session.status not in allowed:
        expected = " or ".join(sorted(str(s.value) for s in allowed))
        raise InvalidTransition(
            f"Cannot {action} a session that is '{session.status}'. "
            f"A session must be '{expected}' to {action}."
        )


def _require_owner(session, actor):
    if actor.id != session.user_id:
        raise PermissionDenied("Only the user who booked this session can do that.")


def _require_assigned_provider(session, actor):
    if actor.id != session.provider_id:
        raise PermissionDenied("Only the provider assigned to this session can do that.")


def _require_participant(session, actor):
    if actor.id not in (session.user_id, session.provider_id):
        raise PermissionDenied("You are not part of this session.")


def _money(value):
    return f"₹{value:.2f}"


def billable_minutes(elapsed_seconds):
    unit = settings.BILLING_UNIT_SECONDS
    return max(1, math.ceil(max(elapsed_seconds, 0) / unit))


# ---- lifecycle -------------------------------------------------------------


@transaction.atomic
def create_session(user):
    return Session.objects.create(user=user)


@transaction.atomic
def assign_session(session_id, actor, provider_id):
    session = _lock(session_id)
    _require_owner(session, actor)
    _require_state(session, "assign")
    try:
        provider = User.objects.get(pk=provider_id, role=User.Role.PROVIDER)
    except (User.DoesNotExist, ValueError, TypeError):
        raise DomainError("No provider with that id.")
    session.provider = provider
    session.status = S.ASSIGNED
    session.assigned_at = clock.now()
    session.save(update_fields=["provider", "status", "assigned_at"])
    return session


@transaction.atomic
def accept_session(session_id, actor):
    session = _lock(session_id)
    _require_assigned_provider(session, actor)
    _require_state(session, "accept")
    session.status = S.ACCEPTED
    session.accepted_at = clock.now()
    session.save(update_fields=["status", "accepted_at"])
    return session


@transaction.atomic
def reject_session(session_id, actor):
    """Provider declines; the session goes back to the pool so the user can pick someone else."""
    session = _lock(session_id)
    _require_assigned_provider(session, actor)
    _require_state(session, "reject")
    session.provider = None
    session.status = S.UNASSIGNED
    session.assigned_at = None
    session.save(update_fields=["provider", "status", "assigned_at"])
    return session


@transaction.atomic
def cancel_session(session_id, actor):
    session = _lock(session_id)
    _require_owner(session, actor)
    _require_state(session, "cancel")
    session.status = S.CANCELLED
    session.ended_by = Session.EndedBy.USER
    session.end_reason = Session.EndReason.CANCELLED
    session.ended_at = clock.now()
    session.save(update_fields=["status", "ended_by", "end_reason", "ended_at"])
    return session


@transaction.atomic
def start_session(session_id, actor):
    session = _lock(session_id)
    _require_owner(session, actor)
    _require_state(session, "start")

    if (
        Session.objects.filter(user_id=session.user_id, status=S.IN_PROGRESS)
        .exclude(pk=session.pk)
        .exists()
    ):
        raise ActiveSessionExists("You already have a session in progress. End it before starting another.")

    rate = session.provider.rate_per_minute
    if rate is None:
        raise DomainError("This provider has no per-minute rate configured.")

    required = rate * settings.MIN_BALANCE_MULTIPLIER
    wallet = wallet_services.lock_wallet(session.user_id)
    if wallet.balance < required:
        raise InsufficientBalance(
            f"You need at least {_money(required)} in your wallet to start "
            f"({settings.MIN_BALANCE_MULTIPLIER} x {_money(rate)} per minute). "
            f"Current balance is {_money(wallet.balance)}."
        )

    now = clock.now()
    session.rate_per_minute = rate  # frozen from here on
    session.status = S.IN_PROGRESS
    session.started_at = now
    try:
        with transaction.atomic():
            session.save(update_fields=["rate_per_minute", "status", "started_at"])
    except IntegrityError:
        raise ActiveSessionExists("You already have a session in progress. End it before starting another.")

    _settle(session, now)  # charges minute 1
    return session


@transaction.atomic
def bill_session(session_id, actor=None):
    """Charge whatever minutes are due. Safe to call as often as you like."""
    session = _lock(session_id)
    if actor is not None:
        _require_participant(session, actor)
    _require_state(session, "bill")
    _settle(session, clock.now())
    return session


@transaction.atomic
def end_session(session_id, actor):
    session = _lock(session_id)
    _require_participant(session, actor)
    _require_state(session, "end")

    now = clock.now()
    _settle(session, now)  # make sure everything up to now is paid for first
    if session.status == S.IN_PROGRESS:
        who = Session.EndedBy.USER if actor.id == session.user_id else Session.EndedBy.PROVIDER
        _finish(session, ended_by=who, ended_at=now)
    # else: the wallet ran dry while settling, and the system already ended it.
    return session


# ---- billing core ----------------------------------------------------------


def _settle(session, now):
    """Bring the session's charges up to `now`. Caller holds the session lock."""
    elapsed = (now - session.started_at).total_seconds()
    due = billable_minutes(elapsed)
    rate = session.rate_per_minute

    while session.billed_minutes < due:
        minute = session.billed_minutes + 1
        try:
            wallet_services.debit(
                session.user_id,
                rate,
                key=f"session:{session.pk}:minute:{minute}",
                description=f"Session #{session.pk} minute {minute}",
            )
        except wallet_services.InsufficientFunds:
            paid_until = session.started_at + timedelta(
                seconds=session.billed_minutes * settings.BILLING_UNIT_SECONDS
            )
            _finish(
                session,
                ended_by=Session.EndedBy.SYSTEM,
                ended_at=paid_until,
                reason=Session.EndReason.INSUFFICIENT_BALANCE,
            )
            return
        session.billed_minutes = minute
        session.total_billed = rate * minute

    session.save(update_fields=["billed_minutes", "total_billed"])


def _finish(session, ended_by, ended_at, reason=""):
    session.status = S.COMPLETED
    session.ended_by = ended_by
    session.end_reason = reason
    session.ended_at = ended_at
    session.talk_seconds = max(0, int((ended_at - session.started_at).total_seconds()))
    session.save(
        update_fields=[
            "status",
            "ended_by",
            "end_reason",
            "ended_at",
            "talk_seconds",
            "billed_minutes",
            "total_billed",
        ]
    )
