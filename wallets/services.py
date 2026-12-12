"""All wallet mutations go through this module.

Pattern used by credit() and debit():

    1. open a transaction
    2. lock the wallet row (SELECT ... FOR UPDATE)
    3. if a ledger entry with this idempotency key exists, do nothing
    4. otherwise change the balance and write the ledger entry

Because the wallet row is locked, two concurrent requests for the same wallet
are serialised, so step 3 can't race. The unique index on
LedgerEntry.idempotency_key is the backstop if anything ever bypasses that.
"""
import uuid
from decimal import Decimal

from django.db import transaction
from django.utils import timezone

from common.exceptions import Conflict

from .models import LedgerEntry, RechargeTransaction, Wallet


class InsufficientFunds(Exception):
    """Raised by debit(). Internal; callers translate it to an API error."""


def lock_wallet(user_id):
    return Wallet.objects.select_for_update().get(user_id=user_id)


def credit(user_id, amount, key, description=""):
    """Add money. Returns (entry, created). created=False means `key` was already applied."""
    amount = Decimal(amount)
    with transaction.atomic():
        wallet = lock_wallet(user_id)
        existing = LedgerEntry.objects.filter(idempotency_key=key).first()
        if existing:
            return existing, False
        wallet.balance += amount
        wallet.save(update_fields=["balance", "updated_at"])
        entry = LedgerEntry.objects.create(
            wallet=wallet,
            kind=LedgerEntry.Kind.CREDIT,
            amount=amount,
            balance_after=wallet.balance,
            idempotency_key=key,
            description=description,
        )
        return entry, True


def debit(user_id, amount, key, description=""):
    """Take money. Returns (entry, created). Raises InsufficientFunds, never goes negative."""
    amount = Decimal(amount)
    with transaction.atomic():
        wallet = lock_wallet(user_id)
        existing = LedgerEntry.objects.filter(idempotency_key=key).first()
        if existing:
            return existing, False
        if wallet.balance < amount:
            raise InsufficientFunds(f"balance {wallet.balance} < {amount}")
        wallet.balance -= amount
        wallet.save(update_fields=["balance", "updated_at"])
        entry = LedgerEntry.objects.create(
            wallet=wallet,
            kind=LedgerEntry.Kind.DEBIT,
            amount=amount,
            balance_after=wallet.balance,
            idempotency_key=key,
            description=description,
        )
        return entry, True


# ---- Mock recharge ---------------------------------------------------------


def initiate_recharge(user, amount):
    reference = f"rch_{uuid.uuid4().hex[:16]}"
    return RechargeTransaction.objects.create(user=user, amount=Decimal(amount), reference=reference)


def process_recharge_callback(reference, new_status):
    """Handle the (mock) gateway callback. Safe to call any number of times.

    Returns (recharge, credited) where `credited` is True only on the call that
    actually moved money.

    pending -> success|failed is the only state change allowed. Repeating the
    same outcome is a no-op. Reporting the *opposite* outcome for a finished
    transaction is a 409, since a gateway flipping its mind is something a human
    should look at rather than something we silently apply.
    """
    with transaction.atomic():
        recharge = RechargeTransaction.objects.select_for_update().get(reference=reference)

        if recharge.status == new_status:
            return recharge, False

        if recharge.status != RechargeTransaction.Status.PENDING:
            raise Conflict(
                f"Recharge {reference} is already '{recharge.status}'; "
                f"cannot change it to '{new_status}'."
            )

        recharge.status = new_status
        recharge.completed_at = timezone.now()
        recharge.save(update_fields=["status", "completed_at"])

        if new_status == RechargeTransaction.Status.SUCCESS:
            credit(
                recharge.user_id,
                recharge.amount,
                key=f"recharge:{recharge.reference}",
                description=f"Wallet recharge {recharge.reference}",
            )
            return recharge, True
        return recharge, False
