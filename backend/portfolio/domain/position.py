"""Replay channel-level cost pools before valuing individual or combined positions.

The ledger supplies channels.UserChannel instances through transactions. Group by primary
key so archived and newly created channels with the same name stay distinct.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal
from typing import TYPE_CHECKING
from uuid import UUID

from django.contrib.auth.models import User
from django.utils import timezone

from portfolio.domain.ledger import CENT, ZERO, Ledger, Settlement, load_ledger
from portfolio.domain.valuation import (
    MAX_MISSED,
    Calendar,
    OpeningMark,
    QuoteGaps,
    ValuationMark,
    disclosure_gaps,
    opening_value,
    settlement_cutoff,
    valuation_instant,
)
from portfolio.models import Asset, AssetPrice, AssetRule, FxRate, Transaction

if TYPE_CHECKING:
    from channels.models import UserChannel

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
    valuation_fx_date: str | None
    cost_per_share: Decimal | None
    remaining_cost: Decimal
    remaining_cost_original: Decimal
    cost_fx_rate: Decimal | None
    latest_price: Decimal | None
    price_date: str | None
    market_value: Decimal | None
    market_value_original: Decimal | None
    holding_gain: Decimal | None
    holding_gain_pct: Decimal | None
    cumulative_gain_pct: Decimal | None
    realized_gain: Decimal
    holding_days: int
    weight: Decimal | None
    fee_total: Decimal | None
    missing_fee_count: int
    invested_cost: Decimal
    gain_since_open: Decimal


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
    gain_since_open: Decimal
    opening_market_value: Decimal | None = ZERO
    valuation_gaps: QuoteGaps = field(default_factory=QuoteGaps)
    valuation_marks: list[ValuationMark] = field(default_factory=list)
    opening_marks: list[OpeningMark] = field(default_factory=list)
    calendar_expired: bool = False


def percentage(gain: Decimal | None, cost: Decimal) -> Decimal | None:
    """Return a percentage in percentage points for a positive cost basis."""
    return (gain / cost * 100).quantize(CENT) if gain is not None and cost > 0 else None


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

        if kind in (
            Transaction.Type.OPENING_BALANCE,
            Transaction.Type.BUY,
            Transaction.Type.TRANSFER_IN,
        ):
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
        removed = abs(event.shares)
        original_cost, cost = self.proportional_cost(removed)
        self.cost -= cost
        self.original_cost -= original_cost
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

    def value(
        self, day: date, price: AssetPrice | None, fx: Decimal | None, fx_date: str | None
    ) -> PositionRow:
        """Value this pool with its venue price and currency's latest known exchange rate."""
        original_value = self.shares * price.price if price else None
        value = original_value * fx if original_value is not None and fx is not None else None
        if self.shares == 0:
            value = original_value = ZERO
        unrealized = value - self.cost if value is not None else None
        cost_rate = None
        if self.asset.currency == Asset.Currency.CNY:
            cost_rate = Decimal(1)
        elif self.original_cost:
            cost_rate = (self.cost / self.original_cost).quantize(Decimal("0.000001"))
        # Use the unrounded return numerator and retain known realized gains if a price is missing.
        since_open = self.realized - self.opening + (unrealized or ZERO)
        return PositionRow(
            asset_id=self.asset.pk,
            asset_code=self.asset.code,
            asset_name=self.asset.name,
            asset_type=self.asset.type,
            venue=self.venue,
            currency=self.asset.currency,
            channel_id=self.channel.pk if self.channel else None,
            channel_name=self.channel.display_name if self.channel else None,
            shares=self.shares,
            available_shares=self.shares - self.reserved,
            valuation_fx_rate=fx,
            valuation_fx_date=fx_date,
            remaining_cost=self.cost,
            remaining_cost_original=self.original_cost.quantize(CENT),
            cost_per_share=(self.original_cost / self.shares).quantize(Decimal("0.0001"))
            if self.shares > 0
            else None,
            cost_fx_rate=cost_rate,
            latest_price=price.price if price else None,
            price_date=str(price.date) if price else None,
            market_value=value,
            market_value_original=original_value.quantize(CENT)
            if original_value is not None
            else None,
            realized_gain=self.realized,
            holding_gain=unrealized,
            holding_gain_pct=percentage(unrealized, self.cost),
            cumulative_gain_pct=percentage(since_open, self.invested)
            if value is not None
            else None,
            holding_days=(day - self.first_day).days,
            weight=ZERO,
            fee_total=None
            if self.missing_fees and not self.known_fees
            else self.fees.quantize(CENT),
            missing_fee_count=self.missing_fees,
            invested_cost=self.invested,
            gain_since_open=since_open,
        )


def sum_asset_amount(
    rows: list[PositionRow], amount: Callable[[PositionRow], Decimal | None]
) -> Decimal:
    """Combine channels before rounding each asset/venue amount, as on the overview."""
    by_asset: dict[tuple[int, str], Decimal] = defaultdict(Decimal)
    for row in rows:
        value = amount(row)
        if value is not None:
            by_asset[row.asset_id, row.venue] += value
    return sum((value.quantize(CENT) for value in by_asset.values()), ZERO).quantize(CENT)


def position_totals(rows: list[PositionRow]) -> PositionTotals:
    """Sum valued positions, retaining realized returns and invested cost after liquidation."""
    held = [row for row in rows if row.shares > 0]
    valued = [row for row in held if row.market_value is not None]
    cost = sum((row.remaining_cost for row in valued), ZERO)
    gain = sum((row.holding_gain or ZERO for row in valued), ZERO)
    return PositionTotals(
        count=len(held),
        market_value=sum_asset_amount(valued, lambda r: r.market_value),
        remaining_cost=sum_asset_amount(valued, lambda r: r.remaining_cost),
        holding_gain=sum_asset_amount(valued, lambda r: r.holding_gain),
        holding_gain_pct=percentage(gain, cost),
        realized_gain=sum_asset_amount(rows, lambda r: r.realized_gain),
        missing_price=sum(r.latest_price is None for r in held),
        missing_fx=sum(r.valuation_fx_rate is None for r in held),
        invested_cost=sum((r.invested_cost for r in rows), ZERO),
        gain_since_open=sum((r.gain_since_open for r in rows), ZERO),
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


def paired_settlements(ledger: Ledger) -> Iterator[tuple[Settlement, Settlement | None]]:
    """Yield paired transfers together at the same position for cost and share replay."""
    destinations = _transfer_destinations(ledger.settlements)
    incoming_ids = {leg.order.pk for leg in destinations.values()}
    for event in ledger.settlements:
        if event.order.pk not in incoming_ids:
            yield event, destinations.get(event.order.pk)


def replay_balances(
    ledger: Ledger, *, transfer_amounts: dict[UUID, Decimal] | None = None
) -> dict[tuple[int, int, str], Balance]:
    """Apply both legs of each transfer at the outgoing leg's place in the replay."""
    buckets: dict[tuple[int, int, str], Balance] = {}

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
    return buckets


def _market_marks(
    balances: list[Balance],
    day: date,
    recorded_by: datetime | None,
    *,
    as_of: datetime | None,
    legacy_prices: bool,
) -> tuple[
    dict[tuple[int, str], OpeningMark],
    set[tuple[int, str]],
    dict[tuple[int, str], AssetPrice],
    dict[str, Decimal],
    bool,
]:
    """Batch-load end-of-day quotes and separate overdue marks from possible later arrivals."""
    assets = {b.asset.pk: b.asset for b in balances}
    price_records = AssetPrice.objects.all()
    rate_records = FxRate.objects.all()
    if recorded_by is not None:
        price_records = price_records.filter(created_at__lte=recorded_by)
        rate_records = rate_records.filter(created_at__lte=recorded_by)
    prices = {
        (p.asset_id, p.kind): p
        for p in price_records.filter(asset_id__in=assets.keys(), date__lte=day)
        .order_by("asset_id", "kind", "-date")
        .distinct("asset_id", "kind")
    }
    fx_quotes = {
        r.base: r
        for r in rate_records.filter(
            base__in={b.asset.currency for b in balances if b.asset.currency != "CNY"},
            quote="CNY",
            date__lte=day,
        )
        .order_by("base", "-date")
        .distinct("base")
    }
    rates = {base: quote.rate for base, quote in fx_quotes.items()}
    rates["CNY"] = Decimal(1)
    versions: dict[int, list[AssetRule]] = defaultdict(list)
    for rule in AssetRule.objects.filter(asset_id__in=assets.keys(), effective_from__lte=day):
        versions[rule.asset_id].append(rule)
    calendars = {
        AssetPrice.Kind.NAV: Calendar.at(as_of, nav_deadline=True),
        AssetPrice.Kind.CLOSE: Calendar.at(as_of),
    }
    marks: dict[tuple[int, str], OpeningMark] = {}
    provisional: set[tuple[int, str]] = set()
    for balance in balances:
        kind = (
            AssetPrice.Kind.CLOSE
            if balance.venue == Transaction.Venue.EXCHANGE
            else AssetPrice.Kind.NAV
        )
        asset = balance.asset
        key = (asset.pk, kind)
        if key not in marks:
            candidates, missed = disclosure_gaps(
                asset, kind, day, prices.get(key), versions[asset.pk], calendars[kind]
            )
            # Pre-0005 evidence is reconciled using its original non-expiring prices.
            if missed >= MAX_MISSED and not legacy_prices:
                prices.pop(key, None)
            price = prices.get(key)
            fx = fx_quotes.get(asset.currency)
            marks[key] = OpeningMark(
                asset=asset.pk,
                kind=kind,
                currency=asset.currency,
                shares="0",
                price=str(price.price) if price else None,
                price_days=sorted(str(d) for _, _, d in candidates),
                needs_fx=asset.currency != "CNY" and (fx is None or fx.date < day),
                rate=str(rates[asset.currency]) if asset.currency in rates else None,
                rate_date=str(fx.date) if fx else None,
            )
            if missed or price is None or asset.currency not in rates:
                provisional.add(key)
    return marks, provisional, prices, rates, any(c.expired for c in calendars.values())


def calculate_positions(  # noqa: PLR0912, PLR0913
    user: User,
    today: date | None = None,
    *,
    include_zero: bool = False,
    group: str = "channel",
    ledger: Ledger | None = None,
    legacy_prices: bool = False,
    as_of: datetime | None = None,
) -> tuple[list[PositionRow], PositionTotals]:
    """Replay each channel independently and optionally combine costs per asset and venue."""
    instant = as_of or timezone.now()
    local_day = timezone.localdate(instant)
    day = today or local_day
    ledger = ledger or load_ledger(user, day)
    balances = list(replay_balances(ledger).values())
    if group == "asset":
        combined: dict[tuple[int, str], Balance] = {}
        # 仍持有份额的渠道；已清仓渠道不参与归属，避免把单渠道持仓误判为多渠道。
        live_channels: dict[tuple[int, str], dict[int, UserChannel]] = defaultdict(dict)
        for b in balances:
            asset_key = (b.asset.pk, b.venue)
            if asset_key not in combined:
                combined[asset_key] = Balance(b.asset, b.channel, b.venue, b.first_day)
            if b.shares > 0 and b.channel is not None:
                live_channels[asset_key][b.channel.pk] = b.channel
            combined[asset_key].merge(b)
        for key, merged_row in combined.items():
            live = live_channels.get(key)
            if live:
                # 唯一持仓渠道时保留名称；跨多渠道持仓无法归属单一渠道。
                merged_row.channel = next(iter(live.values())) if len(live) == 1 else None
        balances = list(combined.values())

    marks, provisional, prices, rates, expired = _market_marks(
        balances,
        day,
        ledger.recorded_by,
        as_of=valuation_instant(day, instant)
        if ledger.recorded_by is None
        else settlement_cutoff(day),
        legacy_prices=legacy_prices,
    )
    opening_keys = {
        (e.order.asset_id, e.order.venue)
        for e in ledger.settlements
        if e.day == day and e.order.type == Transaction.Type.OPENING_BALANCE
    }
    incomplete = False
    rows = []
    held: list[ValuationMark] = []
    for balance in balances:
        kind = (
            AssetPrice.Kind.CLOSE
            if balance.venue == Transaction.Venue.EXCHANGE
            else AssetPrice.Kind.NAV
        )
        asset = balance.asset
        key = (asset.pk, kind)
        if balance.shares > 0 or (asset.pk, balance.venue) in opening_keys:
            incomplete |= key in provisional
        if balance.shares > 0:
            held.append(ValuationMark(**marks[key], cost=str(balance.cost)))
            held[-1]["shares"] = str(balance.shares)
        rows.append(
            balance.value(day, prices.get(key), rates.get(asset.currency), marks[key]["rate_date"])
        )
    totals = position_totals(rows)
    if incomplete:
        totals.valuation_marks = [m for m in held if m["price_days"] or m["needs_fx"]]
    else:
        for mark in marks.values():
            mark["price_days"] = []
            mark["needs_fx"] = False
    for exposure in totals.valuation_marks:
        totals.valuation_gaps.prices.update(
            (exposure["asset"], exposure["kind"], date.fromisoformat(d))
            for d in exposure["price_days"]
        )
        if exposure["needs_fx"]:
            totals.valuation_gaps.rates.add((exposure["currency"], "CNY", day))
    totals.calendar_expired = expired
    totals.opening_marks = _opening_marks(ledger, marks)
    values = [opening_value(mark) for mark in totals.opening_marks]
    totals.opening_market_value = (
        None if None in values else sum((v for v in values if v is not None), ZERO)
    )
    total_value = sum((row.market_value or ZERO for row in rows if row.shares > 0), ZERO)
    for row in rows:
        row.weight = percentage(row.market_value, total_value)
    rows.sort(key=lambda r: r.market_value or ZERO, reverse=True)
    return [row for row in rows if include_zero or row.shares > 0], totals


def _opening_marks(
    ledger: Ledger,
    market: dict[tuple[int, str], OpeningMark],
) -> list[OpeningMark]:
    """Value newly imported shares at the same closing marks as the snapshot."""
    shares: dict[tuple[int, str], Decimal] = defaultdict(Decimal)
    for event in ledger.settlements:
        tx = event.order
        if event.day == ledger.day and tx.type == Transaction.Type.OPENING_BALANCE and event.shares:
            kind = (
                AssetPrice.Kind.NAV if tx.venue == Transaction.Venue.OTC else AssetPrice.Kind.CLOSE
            )
            shares[tx.asset_id, kind] += event.shares
    marks: list[OpeningMark] = []
    for key, quantity in shares.items():
        mark = market[key].copy()
        mark["shares"] = str(quantity)
        marks.append(mark)
    return marks
