"""Dated settlements and investor cash flows shared by positions, snapshots and returns."""

from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal

from django.contrib.auth.models import User

from portfolio.models import RedemptionReceipt, Transaction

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


@dataclass
class Ledger:
    """Accounting effects through a single closing date, expressed in CNY except settlements."""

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
    investor_flows: dict[date, Decimal] = field(default_factory=lambda: defaultdict(Decimal))

    def cash(self, day: date, inflow: Decimal) -> None:
        """Record one portfolio deposit or withdrawal and its opposite investor flow."""
        self.investor_flows[day] -= inflow
        if day == self.day:
            self.net_inflow += inflow

    def buy(self, tx: Transaction) -> None:
        """Separate payment, settlement and refund, including historical pending days."""
        assert tx.amount is not None
        paid = tx.amount * tx.fx_rate
        self.cash(tx.trade_date, paid)
        effective = (
            tx.confirm_date
            if tx.venue == Transaction.Venue.OTC and tx.confirm_date
            else tx.trade_date
        )
        if tx.status == Transaction.Status.FAILED:
            if tx.failed_on is not None and tx.failed_on <= self.day:
                self.cash(tx.failed_on, -paid)
                return
        elif tx.status == Transaction.Status.CONFIRMED and effective <= self.day:
            confirmed = tx.confirmed_amount if tx.confirmed_amount is not None else tx.amount
            self.cash(effective, -(tx.amount - confirmed) * tx.fx_rate)
            self.settlements.append(
                Settlement(
                    tx, effective, tx.created_at, tx.shares or ZERO, confirmed, tx.fx_rate, tx.fee
                )
            )
            return
        self.in_transit += paid

    def sell(self, tx: Transaction, fill: Transaction | RedemptionReceipt, day: date) -> None:
        """Book the platform's net redemption once per effective receipt."""
        net = fill.net_proceeds
        if net is None:
            assert fill.amount is not None and fill.fee is not None
            net = fill.amount - fill.fee
        self.cash(day, -net * fill.fx_rate)
        self.settlements.append(
            Settlement(tx, day, fill.created_at, fill.shares or ZERO, net, fill.fx_rate, fill.fee)
        )

    def redemption(self, tx: Transaction) -> None:
        """Replay confirmations and reserve only the shares still awaiting a platform result."""
        remaining = tx.shares or ZERO
        receipts = list(tx.receipts.all())
        if tx.status == Transaction.Status.FAILED:
            if tx.failed_on is not None and tx.failed_on <= self.day:
                remaining = ZERO
        elif receipts:
            for receipt in receipts:
                if receipt.confirm_date <= self.day:
                    self.sell(tx, receipt, receipt.confirm_date)
                    remaining -= receipt.shares
                    if receipt.remainder != RedemptionReceipt.Remainder.DEFER:
                        remaining = ZERO
        elif tx.status == Transaction.Status.CONFIRMED:
            effective = (
                tx.confirm_date
                if tx.venue == Transaction.Venue.OTC and tx.confirm_date
                else tx.trade_date
            )
            if effective <= self.day:
                self.sell(tx, tx, effective)
                remaining = ZERO
        if tx.venue == Transaction.Venue.OTC:
            self.reserved_shares[(tx.asset_id, tx.channel_id, tx.venue)] += remaining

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
        self.settlements.append(
            Settlement(tx, tx.trade_date, tx.created_at, tx.shares, tx.amount, tx.fx_rate, tx.fee)
        )
        amount = tx.amount * tx.fx_rate
        if tx.type == Transaction.Type.OPENING_BALANCE:
            self.investor_flows[tx.trade_date] -= amount
        elif tx.type == Transaction.Type.CASH_DIVIDEND:
            self.investor_flows[tx.trade_date] += amount
            if tx.trade_date == self.day:
                self.cash_dividend += amount
        elif tx.type in (Transaction.Type.TRANSFER_OUT, Transaction.Type.TRANSFER_IN):
            fee = (
                (tx.fee or ZERO) * tx.fx_rate if tx.type == Transaction.Type.TRANSFER_OUT else ZERO
            )
            self.investor_flows[tx.trade_date] -= fee
            if tx.trade_date == self.day:
                self.has_transfer = True
                self.transfer_fee += fee


def load_ledger(user: User, day: date) -> Ledger:
    """Replay non-void applications and settled receipts through day, in accounting order."""
    ledger = Ledger(day)
    orders = (
        Transaction.objects.filter(user=user, trade_date__lte=day)
        .exclude(status=Transaction.Status.VOIDED)
        .select_related("asset", "channel")
        .prefetch_related("receipts")
        .order_by("created_at", "pk")
    )
    for order in orders:
        ledger.record(order)
    ledger.settlements.sort(key=lambda event: (event.day, event.booked_at, event.order.pk))
    return ledger
