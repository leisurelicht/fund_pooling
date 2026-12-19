"""Dated settlements and investor cash flows shared by positions, snapshots and returns."""

from bisect import bisect_left
from collections import defaultdict
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal
from itertools import pairwise

from django.contrib.auth.models import User

from market_data.models import Asset
from transactions.domain.ledger_orders import load_orders
from transactions.models import RedemptionReceipt, Transaction

ZERO = Decimal("0")
CENT = Decimal("0.01")


@dataclass(frozen=True)
class Settlement:
    """A position change on its effective date. A redemption amount is already net."""

    order: Transaction
    day: date
    booked_at: datetime
    shares: Decimal
    amount: Decimal
    fx: Decimal
    fee: Decimal | None

    @property
    def share_change(self) -> Decimal:
        """Transfers and adjustments already store signed units. Sales store units sold."""
        if self.order.type == Transaction.Type.SELL:
            return -self.shares
        if self.order.type == Transaction.Type.CASH_DIVIDEND:
            return ZERO
        return self.shares


@dataclass
class Ledger:
    """Closing cash and reservations, with events since the preceding requested close."""

    day: date
    settlements: list[Settlement] = field(default_factory=list)
    in_transit: Decimal = ZERO
    net_inflow: Decimal = ZERO
    cash_dividend: Decimal = ZERO
    transfer_fee: Decimal = ZERO
    has_transfer: bool = False
    reserved_shares: dict[tuple[int, int, str], Decimal] = field(
        default_factory=lambda: defaultdict(Decimal)
    )
    # (effective day, booking time, order id) to signed changes in reserved shares.
    reservations: list[tuple[date, datetime, Transaction, Decimal]] = field(default_factory=list)
    investor_flows: dict[date, Decimal] = field(default_factory=lambda: defaultdict(Decimal))

    def cash(self, day: date, inflow: Decimal) -> None:
        """Record one portfolio deposit or withdrawal and its opposite investor flow."""
        self.investor_flows[day] -= inflow
        if day == self.day:
            self.net_inflow += inflow

    def sell(self, tx: Transaction, fill: Transaction | RedemptionReceipt, day: date) -> None:
        """Book the platform's net redemption once per effective receipt."""
        net = fill.net_proceeds
        assert net is not None and fill.shares is not None
        self.cash(day, -net * fill.fx_rate)
        self.settlements.append(
            Settlement(tx, day, fill.created_at, fill.shares, net, fill.fx_rate, fill.fee)
        )


class _Postings:
    """Route each effect to the first requested close that can see it."""

    def __init__(self, days: list[date]) -> None:
        self.days = days
        self.end = days[-1]
        self.closes = {day: Ledger(day) for day in days}

    def at(self, day: date) -> Ledger:
        """The first close includes all prior history, even across a snapshot gap."""
        return self.closes[self.days[bisect_left(self.days, day)]]

    def buy(self, tx: Transaction) -> None:
        """Post payment and resolution independently, including backdated confirmations."""
        assert tx.amount is not None
        paid = tx.amount * tx.fx_rate
        payment = self.at(tx.trade_date) if tx.trade_date <= self.end else None
        if payment:
            payment.cash(tx.trade_date, paid)
        resolution = None
        if tx.status == Transaction.Status.FAILED:
            assert tx.failed_on is not None
            if tx.failed_on <= self.end:
                resolution = self.at(tx.failed_on)
                resolution.cash(tx.failed_on, -paid)
        elif tx.status == Transaction.Status.CONFIRMED:
            otc = tx.venue == Transaction.Venue.OTC
            effective = tx.confirm_date if otc else tx.trade_date
            confirmed = tx.confirmed_amount if otc else tx.amount
            assert effective is not None and confirmed is not None and tx.shares is not None
            if effective <= self.end:
                resolution = self.at(effective)
                resolution.cash(effective, -(tx.amount - confirmed) * tx.fx_rate)
                resolution.settlements.append(
                    Settlement(
                        tx, effective, tx.created_at, tx.shares, confirmed, tx.fx_rate, tx.fee
                    )
                )
        # Cash is pending only on closes between payment and resolution.
        if payment and (resolution is None or payment.day < resolution.day):
            payment.in_transit += paid
            if resolution:
                resolution.in_transit -= paid

    def redemption(self, tx: Transaction) -> None:
        """Replay confirmations and reserve only the shares still awaiting a platform result."""
        if tx.venue == Transaction.Venue.EXCHANGE:
            if tx.status == Transaction.Status.CONFIRMED:
                self.at(tx.trade_date).sell(tx, tx, tx.trade_date)
            return

        assert tx.shares is not None
        remaining = tx.shares

        def reserve(day: date, booked: datetime, change: Decimal) -> None:
            ledger = self.at(day)
            ledger.reservations.append((day, booked, tx, change))
            ledger.reserved_shares[(tx.asset_id, tx.channel_id, tx.venue)] += change

        reserve(tx.share_history_start, tx.created_at, remaining)
        if tx.status == Transaction.Status.FAILED:
            assert tx.failed_on is not None
            if tx.failed_on <= self.end:
                reserve(tx.failed_on, tx.created_at, -remaining)
            return
        for receipt in tx.receipts.all():
            if receipt.confirm_date <= self.end:
                self.at(receipt.confirm_date).sell(tx, receipt, receipt.confirm_date)
                released = (
                    receipt.shares
                    if receipt.remainder == RedemptionReceipt.Remainder.DEFER
                    else remaining
                )
                reserve(receipt.confirm_date, receipt.created_at, -released)
                remaining -= released
        cancellation = getattr(tx, "remainder_cancellation", None)
        if cancellation and cancellation.cancelled_on <= self.end:
            reserve(
                cancellation.cancelled_on, cancellation.created_at, -cancellation.released_shares
            )

    def record(self, tx: Transaction) -> None:
        """Apply a transaction, using child receipts in place of the parent settlement."""
        if tx.type == Transaction.Type.BUY:
            self.buy(tx)
            return
        if tx.type == Transaction.Type.SELL:
            self.redemption(tx)
            return
        if tx.status != Transaction.Status.CONFIRMED:
            return
        assert tx.amount is not None and tx.shares is not None
        ledger = self.at(tx.trade_date)
        ledger.settlements.append(
            Settlement(tx, tx.trade_date, tx.created_at, tx.shares, tx.amount, tx.fx_rate, tx.fee)
        )
        amount = tx.amount * tx.fx_rate
        if tx.type == Transaction.Type.OPENING_BALANCE:
            ledger.investor_flows[tx.trade_date] -= amount
        elif tx.type == Transaction.Type.CASH_DIVIDEND:
            ledger.investor_flows[tx.trade_date] += amount
            if tx.trade_date == ledger.day:
                ledger.cash_dividend += amount
        elif tx.type in (Transaction.Type.TRANSFER_OUT, Transaction.Type.TRANSFER_IN):
            fee = (
                (tx.fee or ZERO) * tx.fx_rate if tx.type == Transaction.Type.TRANSFER_OUT else ZERO
            )
            ledger.investor_flows[tx.trade_date] -= fee
            if tx.trade_date == ledger.day:
                ledger.has_transfer = True
                ledger.transfer_fee += fee


def first_posting_date(order: Transaction) -> date | None:
    """First cash or settlement effect of an order, independent of share reservations."""
    if order.type == Transaction.Type.SELL and order.venue == Transaction.Venue.OTC:
        return min((fill.confirm_date for fill in order.receipts.all()), default=None)
    return order.share_history_start


def load_ledger(
    user: User, day: date, *, asset: Asset | None = None, share_relations: bool = False
) -> Ledger:
    """Replay non-void applications and settled receipts through day, in accounting order."""
    orders = load_orders(user, day, asset=asset, share_relations=share_relations)
    return replay_ledger(orders, day)


def replay_ledger(orders: list[Transaction], day: date) -> Ledger:
    """Apply only orders visible on this day, even when loaded through a later close."""
    return next(replay_interval(orders, [day]))


def replay_interval(orders: list[Transaction], days: list[date]) -> Iterator[Ledger]:
    """Yield one full opening ledger, then only new events with cumulative pending balances."""
    if not days or any(a >= b for a, b in pairwise(days)):
        raise ValueError("重放日期必须非空且严格递增")
    postings = _Postings(days)
    for order in orders:
        if order.share_history_start <= postings.end:
            postings.record(order)

    pending = ZERO
    reserved: dict[tuple[int, int, str], Decimal] = defaultdict(Decimal)
    for day in days:
        # Do not retain a copy of all outstanding reservations for every prior close.
        ledger = postings.closes.pop(day)
        ledger.settlements.sort(key=lambda event: (event.day, event.booked_at, event.order.pk))
        pending += ledger.in_transit
        ledger.in_transit = pending
        for key, change in ledger.reserved_shares.items():
            reserved[key] += change
        ledger.reserved_shares = reserved.copy()
        yield ledger
