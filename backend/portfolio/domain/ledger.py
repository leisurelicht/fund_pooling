"""Dated settlements and investor cash flows shared by positions, snapshots and returns."""

from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal

from django.contrib.auth.models import User
from django.db.models import Prefetch, Q

from portfolio.models import Asset, RedemptionReceipt, Transaction

ZERO = Decimal("0")
CENT = Decimal("0.01")


def proceeds(fill: Transaction | RedemptionReceipt) -> Decimal:
    """Prefer the platform's net amount, including explicit zero and rounding differences."""
    if fill.net_proceeds is not None:
        return fill.net_proceeds
    assert fill.amount is not None and fill.fee is not None
    return fill.amount - fill.fee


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
        """Signed settled units, including historical out-legs recorded with either sign."""
        if self.order.type in (Transaction.Type.SELL, Transaction.Type.TRANSFER_OUT):
            return -abs(self.shares)
        if self.order.type in (
            Transaction.Type.OPENING_BALANCE,
            Transaction.Type.BUY,
            Transaction.Type.TRANSFER_IN,
            Transaction.Type.REINVEST_DIVIDEND,
            Transaction.Type.SHARE_ADJUSTMENT,
        ):
            return self.shares
        return ZERO


@dataclass
class Ledger:
    """Accounting effects through a single closing date, expressed in CNY except settlements."""

    day: date
    recorded_by: datetime | None = None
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

    def buy(self, tx: Transaction) -> None:
        """Separate payment, settlement and refund, including historical pending days."""
        assert tx.amount is not None
        paid = tx.amount * tx.fx_rate
        if tx.trade_date <= self.day:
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
        if tx.trade_date <= self.day:
            self.in_transit += paid

    def sell(self, tx: Transaction, fill: Transaction | RedemptionReceipt, day: date) -> None:
        """Book the platform's net redemption once per effective receipt."""
        net = proceeds(fill)
        self.cash(day, -net * fill.fx_rate)
        self.settlements.append(
            Settlement(tx, day, fill.created_at, fill.shares or ZERO, net, fill.fx_rate, fill.fee)
        )

    def redemption(self, tx: Transaction) -> None:
        """Replay confirmations and reserve only the shares still awaiting a platform result."""
        remaining = tx.shares or ZERO

        def reserve(day: date, booked: datetime, change: Decimal) -> None:
            if tx.venue == Transaction.Venue.OTC and change:
                self.reservations.append((day, booked, tx, change))
                self.reserved_shares[(tx.asset_id, tx.channel_id, tx.venue)] += change

        reserve(tx.share_history_start, tx.created_at, remaining)
        receipts = list(tx.receipts.all())
        if tx.status == Transaction.Status.FAILED:
            if tx.failed_on is not None and tx.failed_on <= self.day:
                reserve(tx.failed_on, tx.created_at, -remaining)
        elif receipts:
            for receipt in receipts:
                if receipt.confirm_date <= self.day:
                    self.sell(tx, receipt, receipt.confirm_date)
                    released = (
                        receipt.shares
                        if receipt.remainder == RedemptionReceipt.Remainder.DEFER
                        else remaining
                    )
                    reserve(receipt.confirm_date, receipt.created_at, -released)
                    remaining -= released
            cancellation = getattr(tx, "remainder_cancellation", None)
            if (
                cancellation
                and cancellation.cancelled_on <= self.day
                and (self.recorded_by is None or cancellation.created_at <= self.recorded_by)
            ):
                reserve(
                    cancellation.cancelled_on,
                    cancellation.created_at,
                    -cancellation.released_shares,
                )
        elif tx.status == Transaction.Status.CONFIRMED:
            effective = (
                tx.confirm_date
                if tx.venue == Transaction.Venue.OTC and tx.confirm_date
                else tx.trade_date
            )
            if effective <= self.day:
                self.sell(tx, tx, effective)
                reserve(effective, tx.created_at, -remaining)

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


def load_ledger(
    user: User, day: date, *, asset: Asset | None = None, recorded_by: datetime | None = None
) -> Ledger:
    """Replay non-void applications and settled receipts through day, in accounting order."""
    ledger = Ledger(day, recorded_by=recorded_by)
    receipts = RedemptionReceipt.objects.all()
    if recorded_by is not None:
        receipts = receipts.filter(created_at__lte=recorded_by)
    orders = (
        Transaction.objects.filter(
            Q(trade_date__lte=day)
            | Q(type="buy", venue="otc", status="confirmed", confirm_date__lte=day)
            | Q(type="sell", venue="otc", effective_application_date__lte=day),
            user=user,
            channel__user=user,
        )
        .exclude(status=Transaction.Status.VOIDED)
        .select_related("asset", "channel__preset", "remainder_cancellation")
        .prefetch_related(Prefetch("receipts", queryset=receipts))
        .order_by("created_at", "pk")
    )
    if recorded_by is not None:
        orders = orders.filter(created_at__lte=recorded_by)
    if asset is not None:
        orders = orders.filter(asset=asset)
    for order in orders:
        ledger.record(order)
    ledger.settlements.sort(key=lambda event: (event.day, event.booked_at, event.order.pk))
    return ledger
