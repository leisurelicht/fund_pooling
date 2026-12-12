"""Serialize ledger mutations and check dated holdings and outstanding reservations."""

from collections import defaultdict
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal

from django.contrib.auth.models import User
from rest_framework.exceptions import APIException, ValidationError

from portfolio.domain.ledger import ZERO, Ledger
from portfolio.domain.position import paired_settlements
from portfolio.models import Transaction


class LedgerConflict(APIException):
    """A proposed entry conflicts with an existing ledger fact."""

    status_code = 409


def lock_book(user_id: int) -> User:
    """First lock for all writes, including a first entry on an empty book."""
    return User.objects.select_for_update().get(pk=user_id)


@dataclass
class ShareChange:
    """Receipt settlement and release of its reservation occur together."""

    settled: Decimal = ZERO
    reserved: Decimal = ZERO
    needs_holding: bool = False


def validate_share_history(
    ledger: Ledger, order: Transaction, *, since: date | None = None
) -> None:
    """Check the selected holding from the new event through subsequent ledger events."""
    changes: dict[tuple[date, datetime, int, int], ShareChange] = defaultdict(ShareChange)
    holding = (order.asset_id, order.channel_id, order.venue)
    for event, destination in paired_settlements(ledger):
        for leg in (event, destination):
            if leg is None:
                continue
            tx = leg.order
            if (tx.asset_id, tx.channel_id, tx.venue) == holding:
                change = changes[event.day, event.booked_at, event.order.pk, 1]
                change.settled += leg.share_change
                change.needs_holding = tx.type in (
                    Transaction.Type.SHARE_ADJUSTMENT,
                    Transaction.Type.CASH_DIVIDEND,
                    Transaction.Type.REINVEST_DIVIDEND,
                )
    for day, booked, tx, reserved in ledger.reservations:
        if (tx.asset_id, tx.channel_id, tx.venue) == holding:
            # Legacy same-day outcomes use the application timestamp. Check the application
            # before bundling a subsequent fill with its release, even when timestamps coincide.
            phase = 0 if reserved > 0 else 1
            changes[day, booked, tx.pk, phase].reserved += reserved

    held = available = ZERO
    first = (since or order.share_history_start, order.created_at, order.pk)
    for key, change in sorted(changes.items()):
        prior_available = available
        previous = held
        held += change.settled
        available += change.settled - change.reserved
        if key[:3] < first:
            continue
        minimum = min(previous, held)
        missing_holding = change.needs_holding and minimum <= 0
        shortage = max(-available, -held, ZERO)
        if missing_holding:
            shortage = max(shortage, Decimal("0.0001") - minimum)
            reason = "该操作要求变动前后均有正份额"
        else:
            reason = f"份额不足，可用 {prior_available} 份"
        if shortage > 0:
            if key[:3] == first:
                raise ValidationError({"detail": reason, "available_shares": str(prior_available)})
            day, _, pk, _ = key
            raise LedgerConflict(
                {
                    "detail": f"{day} 的流水 {pk} 将短缺 {shortage} 份，{reason}",
                    "transaction_id": str(pk),
                    "trade_date": str(day),
                    "shortfall": str(shortage),
                }
            )
