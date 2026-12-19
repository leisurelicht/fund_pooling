"""按资产、个人渠道与场所重放份额、预留和成本，不涉及行情或市值。"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import TYPE_CHECKING
from uuid import UUID

from market_data.models import Asset
from transactions.domain.ledger import ZERO, Ledger, Settlement
from transactions.models import Transaction

if TYPE_CHECKING:
    from channels.models import UserChannel


@dataclass
class Balance:
    """Unrounded state for one pool of shares and its original-currency and CNY costs."""

    asset: Asset
    channel: UserChannel | None
    venue: str
    first_day: date
    reserved: Decimal = ZERO
    shares: Decimal = ZERO
    cost: Decimal = ZERO
    original_cost: Decimal = ZERO
    invested: Decimal = ZERO
    realized: Decimal = ZERO
    opening: Decimal = ZERO
    fees: Decimal = ZERO
    known_fees: int = 0
    missing_fees: int = 0

    def apply(self, event: Settlement, destination: Balance | None = None) -> None:
        """Apply one effective settlement to this channel's weighted-average cost pool."""
        kind = event.order.type
        amount_cny = event.amount * event.fx
        if kind in (Transaction.Type.BUY, Transaction.Type.SELL, Transaction.Type.TRANSFER_OUT):
            if event.fee is None:
                self.missing_fees += 1
            else:
                self.known_fees += 1
                self.fees += event.fee

        if kind in (Transaction.Type.OPENING_BALANCE, Transaction.Type.BUY):
            self.cost += amount_cny
            self.original_cost += event.amount
            self.invested += amount_cny
            if kind == Transaction.Type.OPENING_BALANCE:
                history = event.order.realized_gain or ZERO
                self.opening += history
                self.realized += history
        elif kind in (Transaction.Type.SELL, Transaction.Type.TRANSFER_OUT):
            self._remove_shares(event, destination)
        elif kind == Transaction.Type.CASH_DIVIDEND:
            self.realized += amount_cny
        self.shares += event.share_change

    def proportional_cost(self, shares: Decimal) -> tuple[Decimal, Decimal]:
        """Return original and CNY cost for these units, before either pool is rounded."""
        ratio = shares / self.shares if self.shares > 0 else ZERO
        return self.original_cost * ratio, self.cost * ratio

    def _remove_shares(self, event: Settlement, destination: Balance | None) -> None:
        """Move both cost pools at the effective date, before display rounding."""
        removed = -event.share_change
        original_cost, cost = self.proportional_cost(removed)
        self.cost -= cost
        self.original_cost -= original_cost
        if event.order.type == Transaction.Type.SELL:
            self.realized += event.amount * event.fx - cost
            return

        self.realized -= (event.fee or ZERO) * event.fx
        assert destination is not None
        self.invested -= cost
        destination.shares += removed
        destination.original_cost += original_cost
        destination.cost += cost
        destination.invested += cost

    def merge(self, other: Balance) -> None:
        """Add finished channel pools for the same asset and venue, before rounding."""
        self.first_day = min(self.first_day, other.first_day)
        self.reserved += other.reserved
        self.shares += other.shares
        self.cost += other.cost
        self.original_cost += other.original_cost
        self.invested += other.invested
        self.realized += other.realized
        self.opening += other.opening
        self.fees += other.fees
        self.known_fees += other.known_fees
        self.missing_fees += other.missing_fees


def paired_settlements(ledger: Ledger) -> Iterator[tuple[Settlement, Settlement | None]]:
    """Replay each complete transfer once at the outgoing leg's position."""
    incoming: dict[UUID, Settlement] = {}
    for event in ledger.settlements:
        if event.order.type == Transaction.Type.TRANSFER_IN:
            group = event.order.transfer_group
            if group is None or group in incoming:
                raise ValueError("转入流水缺少转移编号或重复")
            incoming[group] = event

    for event in ledger.settlements:
        if event.order.type == Transaction.Type.TRANSFER_IN:
            continue
        if event.order.type == Transaction.Type.TRANSFER_OUT:
            group = event.order.transfer_group
            if group is None or group not in incoming:
                raise ValueError("转出流水缺少对应转入")
            yield event, incoming.pop(group)
        else:
            yield event, None
    if incoming:
        raise ValueError("转入流水缺少对应转出")


type Balances = dict[tuple[int, int, str], Balance]


def replay_balances(
    ledger: Ledger, *, transfer_amounts: dict[UUID, Decimal] | None = None
) -> Balances:
    """Rebuild unrounded channel pools from a complete ledger."""
    buckets: Balances = {}
    advance_balances(buckets, ledger, transfer_amounts=transfer_amounts)
    return buckets


def advance_balances(
    buckets: Balances, ledger: Ledger, *, transfer_amounts: dict[UUID, Decimal] | None = None
) -> None:
    """Apply new settlements in accounting order and refresh outstanding reservations."""

    def balance_for(event: Settlement) -> Balance:
        tx = event.order
        key = (tx.asset_id, tx.channel_id, tx.venue)
        if key not in buckets:
            buckets[key] = Balance(tx.asset, tx.channel, tx.venue, event.day)
        if tx.type == Transaction.Type.BUY:
            # OTC purchases enter on confirmation but their holding period starts at payment.
            buckets[key].first_day = min(buckets[key].first_day, tx.trade_date)
        return buckets[key]

    for event, incoming in paired_settlements(ledger):
        source = balance_for(event)
        if transfer_amounts is not None and incoming is not None:
            assert event.order.transfer_group is not None
            original, _ = source.proportional_cost(-event.shares)
            transfer_amounts[event.order.transfer_group] = original
        source.apply(event, balance_for(incoming) if incoming is not None else None)
    for key, balance in buckets.items():
        balance.reserved = ledger.reserved_shares.get(key, ZERO)
