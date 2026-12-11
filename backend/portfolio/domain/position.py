"""Replay channel-level cost pools before valuing individual or combined positions."""

from collections import defaultdict
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from uuid import UUID

from django.contrib.auth.models import User
from django.utils import timezone

from portfolio.domain.ledger import CENT, ZERO, Ledger, Settlement, load_ledger
from portfolio.models import Asset, AssetPrice, Channel, FxRate, Transaction

TRANSFER_LEGS = 2


@dataclass
class PositionRow:
    """单条持仓行，字段与架构 §5.5 对齐。"""

    asset_code: str
    asset_name: str
    asset_type: str
    asset_id: int
    channel_id: int | None
    channel_name: str | None
    venue: str
    currency: str
    shares: Decimal
    available_shares: Decimal
    valuation_fx_rate: Decimal | None
    cost_per_share: Decimal | None
    remaining_cost: Decimal
    remaining_cost_original: Decimal
    cost_fx_rate: Decimal
    latest_price: Decimal | None
    price_date: str | None
    market_value: Decimal | None
    market_value_original: Decimal | None
    unrounded_market_value: Decimal | None
    holding_gain: Decimal | None
    holding_gain_pct: Decimal | None
    cumulative_gain_pct: Decimal | None
    realized_gain: Decimal
    holding_days: int
    weight: Decimal | None
    fee_total: Decimal | None
    missing_fee_count: int
    invested_cost: Decimal
    opening_gain: Decimal


@dataclass
class PositionTotals:
    """全量合计（不受分页影响）。"""

    count: int
    market_value: Decimal
    remaining_cost: Decimal
    holding_gain: Decimal
    holding_gain_pct: Decimal | None
    realized_gain: Decimal
    missing_price: int
    missing_fx: int
    invested_cost: Decimal
    opening_gain: Decimal
    opening_market_value: Decimal | None = ZERO


def percentage(gain: Decimal | None, cost: Decimal) -> Decimal | None:
    """Return a percentage in percentage points for a positive cost basis."""
    return (gain / cost * 100).quantize(CENT) if gain is not None and cost > 0 else None


@dataclass
class Balance:
    """Unrounded state for one pool of shares and its original-currency and CNY costs."""

    asset: Asset
    channel: Channel | None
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

    def apply(self, event: Settlement, destination: "Balance | None" = None) -> None:
        """Apply one effective settlement to this channel's weighted-average cost pool."""
        kind = event.order.type
        amount_cny = event.amount * event.fx
        if kind in (Transaction.Type.BUY, Transaction.Type.SELL, Transaction.Type.TRANSFER_OUT):
            if event.fee is None:
                self.missing_fees += 1
            else:
                self.known_fees += 1
                self.fees += event.fee

        if kind in (
            Transaction.Type.OPENING_BALANCE,
            Transaction.Type.BUY,
            Transaction.Type.TRANSFER_IN,
        ):
            self.cost += amount_cny
            self.original_cost += event.amount
            self.invested += amount_cny
            self.shares += event.shares
            if kind == Transaction.Type.OPENING_BALANCE:
                history = event.order.realized_gain or ZERO
                self.opening += history
                self.realized += history
        elif kind in (Transaction.Type.SELL, Transaction.Type.TRANSFER_OUT):
            self._remove_shares(event, destination)
        elif kind == Transaction.Type.CASH_DIVIDEND:
            self.realized += amount_cny
        elif kind in (Transaction.Type.REINVEST_DIVIDEND, Transaction.Type.SHARE_ADJUSTMENT):
            self.shares += event.shares

    def _remove_shares(self, event: Settlement, destination: "Balance | None") -> None:
        """Move both cost pools at the effective date, before display rounding."""
        removed = abs(event.shares)
        ratio = removed / self.shares if self.shares > 0 else ZERO
        cost = self.cost * ratio
        original_cost = self.original_cost * ratio
        self.cost -= cost
        self.original_cost -= original_cost
        self.shares -= removed
        if event.order.type == Transaction.Type.SELL:
            self.realized += event.amount * event.fx - cost
            return

        self.realized -= (event.fee or ZERO) * event.fx
        if destination is None:
            # Historical unpaired legs retain their recorded investment allocation.
            self.invested -= event.amount * event.fx
            return
        self.invested -= cost
        destination.shares += removed
        destination.original_cost += original_cost
        destination.cost += cost
        destination.invested += cost

    def merge(self, other: "Balance") -> None:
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

    def value(self, day: date, price: AssetPrice | None, fx: Decimal | None) -> PositionRow:
        """Value this pool with its venue price and currency's latest known exchange rate."""
        original_value = self.shares * price.price if price else None
        value = original_value * fx if original_value is not None and fx is not None else None
        if self.shares == 0:
            value = original_value = ZERO
        gain = (value - self.cost).quantize(CENT) if value is not None else None
        since_open = gain + self.realized - self.opening if gain is not None else None
        return PositionRow(
            asset_id=self.asset.pk,
            asset_code=self.asset.code,
            asset_name=self.asset.name,
            asset_type=self.asset.type,
            venue=self.venue,
            currency=self.asset.currency,
            channel_id=self.channel.pk if self.channel else None,
            channel_name=self.channel.name if self.channel else None,
            shares=self.shares,
            available_shares=self.shares - self.reserved,
            valuation_fx_rate=fx,
            remaining_cost=self.cost.quantize(CENT),
            remaining_cost_original=self.original_cost.quantize(CENT),
            cost_per_share=(self.original_cost / self.shares).quantize(Decimal("0.0001"))
            if self.shares > 0
            else None,
            cost_fx_rate=(self.cost / self.original_cost).quantize(Decimal("0.000001"))
            if self.original_cost
            else Decimal(1),
            latest_price=price.price if price else None,
            price_date=str(price.date) if price else None,
            market_value=value.quantize(CENT) if value is not None else None,
            unrounded_market_value=value,
            market_value_original=original_value.quantize(CENT)
            if original_value is not None
            else None,
            realized_gain=self.realized.quantize(CENT),
            holding_gain=gain,
            holding_gain_pct=percentage(gain, self.cost),
            cumulative_gain_pct=percentage(since_open, self.invested),
            holding_days=(day - self.first_day).days,
            weight=ZERO,
            fee_total=None
            if self.missing_fees and not self.known_fees
            else self.fees.quantize(CENT),
            missing_fee_count=self.missing_fees,
            invested_cost=self.invested,
            opening_gain=self.opening,
        )


def position_totals(rows: list[PositionRow]) -> PositionTotals:
    """Sum valued positions, retaining realized returns and invested cost after liquidation."""
    held = [row for row in rows if row.shares > 0]
    valued = [row for row in held if row.market_value is not None]
    cost = sum((row.remaining_cost for row in valued), ZERO).quantize(CENT)
    gain = sum((row.holding_gain or ZERO for row in valued), ZERO).quantize(CENT)
    return PositionTotals(
        count=len(held),
        market_value=sum((r.market_value or ZERO for r in valued), ZERO).quantize(CENT),
        remaining_cost=cost,
        holding_gain=gain,
        holding_gain_pct=percentage(gain, cost),
        realized_gain=sum((r.realized_gain for r in rows), ZERO).quantize(CENT),
        missing_price=sum(r.latest_price is None for r in held),
        missing_fx=sum(r.latest_price is not None and r.market_value is None for r in held),
        invested_cost=sum((r.invested_cost for r in rows), ZERO),
        opening_gain=sum((r.opening_gain for r in rows), ZERO),
    )


def _transfer_destinations(events: list[Settlement]) -> dict[int, Settlement]:
    """Match complete transfers without inferring a partner for legacy single legs."""
    groups: dict[UUID, list[Settlement]] = defaultdict(list)
    for event in events:
        if event.order.transfer_group is not None:
            groups[event.order.transfer_group].append(event)
    destinations = {}
    for legs in groups.values():
        if len(legs) != TRANSFER_LEGS:
            continue
        outgoing, incoming = sorted(legs, key=lambda leg: leg.shares)
        if (
            outgoing.order.type == Transaction.Type.TRANSFER_OUT
            and incoming.order.type == Transaction.Type.TRANSFER_IN
            and outgoing.order.asset_id == incoming.order.asset_id
            and outgoing.day == incoming.day
            and -outgoing.shares == incoming.shares > 0
        ):
            destinations[outgoing.order.pk] = incoming
    return destinations


def _replay_balances(ledger: Ledger) -> list[Balance]:
    """Apply both legs of each transfer at the outgoing leg's place in the replay."""
    buckets: dict[tuple[int, int, str], Balance] = {}

    def balance_for(event: Settlement) -> Balance:
        tx = event.order
        key = (tx.asset_id, tx.channel_id, tx.venue)
        if key not in buckets:
            buckets[key] = Balance(tx.asset, tx.channel, tx.venue, event.day)
        return buckets[key]

    destinations = _transfer_destinations(ledger.settlements)
    incoming_ids = {leg.order.pk for leg in destinations.values()}
    for event in ledger.settlements:
        if event.order.pk in incoming_ids:
            continue
        incoming = destinations.get(event.order.pk)
        balance_for(event).apply(event, balance_for(incoming) if incoming is not None else None)
    for key, balance in buckets.items():
        balance.reserved = ledger.reserved_shares.get(key, ZERO)
    return list(buckets.values())


def calculate_positions(
    user: User,
    today: date | None = None,
    *,
    include_zero: bool = False,
    group: str = "channel",
    ledger: Ledger | None = None,
) -> tuple[list[PositionRow], PositionTotals]:
    """Replay each channel independently and optionally combine costs per asset and venue."""
    day = today or timezone.localdate()
    ledger = ledger or load_ledger(user, day)
    balances = _replay_balances(ledger)
    if group == "asset":
        combined: dict[tuple[int, str], Balance] = {}
        for b in balances:
            asset_key = (b.asset.pk, b.venue)
            if asset_key not in combined:
                combined[asset_key] = Balance(b.asset, None, b.venue, b.first_day)
            combined[asset_key].merge(b)
        balances = list(combined.values())

    prices = {
        (p.asset_id, p.kind): p
        for p in AssetPrice.objects.filter(
            asset_id__in={b.asset.pk for b in balances}, date__lte=day
        )
        .order_by("asset_id", "kind", "-date")
        .distinct("asset_id", "kind")
    }
    rates = {
        r.base: r.rate
        for r in FxRate.objects.filter(
            base__in={b.asset.currency for b in balances if b.asset.currency != "CNY"},
            quote="CNY",
            date__lte=day,
        )
        .order_by("base", "-date")
        .distinct("base")
    }
    rates["CNY"] = Decimal(1)
    rows = []
    for balance in balances:
        kind = (
            AssetPrice.Kind.CLOSE
            if balance.venue == Transaction.Venue.EXCHANGE
            else AssetPrice.Kind.NAV
        )
        rows.append(
            balance.value(
                day, prices.get((balance.asset.pk, kind)), rates.get(balance.asset.currency)
            )
        )
    totals = position_totals(rows)
    totals.opening_market_value = _opening_market_value(ledger, prices, rates)
    for row in rows:
        row.weight = percentage(row.market_value, totals.market_value) or ZERO
    rows.sort(key=lambda r: r.market_value or ZERO, reverse=True)
    return [row for row in rows if include_zero or row.shares > 0], totals


def _opening_market_value(
    ledger: Ledger, prices: dict[tuple[int, str], AssetPrice], rates: dict[str, Decimal]
) -> Decimal | None:
    """Value newly imported shares at the same closing marks as the snapshot."""
    shares: dict[tuple[int, str, str], Decimal] = defaultdict(Decimal)
    for event in ledger.settlements:
        tx = event.order
        if event.day == ledger.day and tx.type == Transaction.Type.OPENING_BALANCE and event.shares:
            kind = (
                AssetPrice.Kind.NAV if tx.venue == Transaction.Venue.OTC else AssetPrice.Kind.CLOSE
            )
            shares[tx.asset_id, kind, tx.asset.currency] += event.shares
    total = ZERO
    for (asset_id, kind_name, currency), quantity in shares.items():
        price = prices.get((asset_id, kind_name))
        rate = rates.get(currency)
        if price is None or rate is None:
            return None
        total += (quantity * price.price * rate).quantize(CENT)
    return total
