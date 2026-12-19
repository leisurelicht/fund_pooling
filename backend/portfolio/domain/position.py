"""Value the cost pools replayed by transactions, individually or combined across channels.

The ledger supplies channels.UserChannel instances through transactions. Group by primary
key so archived and newly created channels with the same name stay distinct.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal
from typing import TYPE_CHECKING, Literal

from django.contrib.auth.models import User
from django.utils import timezone

from market_data.calendar import SHANGHAI
from market_data.models import Asset, AssetPrice
from portfolio.domain.marks import MarketMarks, load_marks, opening_marks, price_kind
from portfolio.domain.valuation import (
    OpeningMark,
    QuoteGaps,
    ValuationMark,
    opening_value,
    valuation_instant,
)
from transactions.domain.balances import Balance, replay_balances
from transactions.domain.ledger import CENT, ZERO, Ledger, load_ledger
from transactions.models import Transaction

if TYPE_CHECKING:
    from channels.models import UserChannel
    from portfolio.domain.market_history import MarketHistory


type Grouping = Literal["asset", "channel"]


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


def _value_position(
    balance: Balance, day: date, price: AssetPrice | None, fx: Decimal | None, fx_date: str | None
) -> PositionRow:
    """Value this pool with its venue price and currency's latest known exchange rate."""
    original_value = balance.shares * price.price if price else None
    value = original_value * fx if original_value is not None and fx is not None else None
    if balance.shares == 0:
        value = original_value = ZERO
    unrealized = value - balance.cost if value is not None else None
    cost_rate = None
    if balance.asset.currency == Asset.Currency.CNY:
        cost_rate = Decimal(1)
    elif balance.original_cost:
        cost_rate = (balance.cost / balance.original_cost).quantize(Decimal("0.000001"))
    # Use the unrounded return numerator and retain known realized gains if a price is missing.
    since_open = balance.realized - balance.opening + (unrealized or ZERO)
    return PositionRow(
        asset_id=balance.asset.pk,
        asset_code=balance.asset.code,
        asset_name=balance.asset.name,
        asset_type=balance.asset.type,
        venue=balance.venue,
        currency=balance.asset.currency,
        channel_id=balance.channel.pk if balance.channel else None,
        channel_name=balance.channel.display_name if balance.channel else None,
        shares=balance.shares,
        available_shares=balance.shares - balance.reserved,
        valuation_fx_rate=fx,
        valuation_fx_date=fx_date,
        remaining_cost=balance.cost,
        remaining_cost_original=balance.original_cost.quantize(CENT),
        cost_per_share=(balance.original_cost / balance.shares).quantize(Decimal("0.0001"))
        if balance.shares > 0
        else None,
        cost_fx_rate=cost_rate,
        latest_price=price.price if price else None,
        price_date=str(price.date) if price else None,
        market_value=value,
        market_value_original=original_value.quantize(CENT) if original_value is not None else None,
        realized_gain=balance.realized,
        holding_gain=unrealized,
        holding_gain_pct=percentage(unrealized, balance.cost),
        cumulative_gain_pct=percentage(since_open, balance.invested) if value is not None else None,
        holding_days=(day - balance.first_day).days,
        weight=ZERO,
        fee_total=None
        if balance.missing_fees and not balance.known_fees
        else balance.fees.quantize(CENT),
        missing_fee_count=balance.missing_fees,
        invested_cost=balance.invested,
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


def group_by_asset(balances: list[Balance]) -> list[Balance]:
    """同资产、同场所合并成本，已清仓渠道不影响当前渠道归属。"""
    combined: dict[tuple[int, str], Balance] = {}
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
    return list(combined.values())


def _value_balances(
    ledger: Ledger, balances: list[Balance], market: MarketMarks
) -> tuple[list[PositionRow], PositionTotals]:
    """计算各行与合计，并冻结暂估及初始持仓使用的同一批报价。"""
    day = ledger.day
    opening_keys = {
        (e.order.asset_id, e.order.venue)
        for e in ledger.settlements
        if e.day == day and e.order.type == Transaction.Type.OPENING_BALANCE
    }
    incomplete = False
    rows = []
    held: list[ValuationMark] = []
    for balance in balances:
        kind = price_kind(balance.venue)
        asset = balance.asset
        key = (asset.pk, kind)
        if balance.shares > 0 or (asset.pk, balance.venue) in opening_keys:
            incomplete |= key in market.provisional
        mark = market.marks[key]
        if balance.shares > 0 and (mark["price_days"] or mark["needs_fx"]):
            frozen = ValuationMark(**mark, cost=str(balance.cost))
            frozen["shares"] = str(balance.shares)
            held.append(frozen)
        rows.append(
            _value_position(
                balance,
                day,
                market.prices.get(key),
                market.rates.get(asset.currency),
                mark["rate_date"],
            )
        )
    totals = position_totals(rows)
    if incomplete:
        totals.valuation_marks = held
    else:
        for mark in market.marks.values():
            mark["price_days"] = []
            mark.pop("awaiting_release", None)
            mark["needs_fx"] = False
    for exposure in totals.valuation_marks:
        totals.valuation_gaps.add_mark(exposure, day)
    totals.calendar_expired = market.calendar_expired
    totals.opening_marks = opening_marks(ledger, market.marks)
    values = [opening_value(mark) for mark in totals.opening_marks]
    totals.opening_market_value = (
        None if None in values else sum((v for v in values if v is not None), ZERO)
    )
    return rows, totals


def calculate_positions(
    user: User,
    today: date | None = None,
    *,
    include_zero: bool = False,
    group: Grouping = "channel",
    as_of: datetime | None = None,
) -> tuple[list[PositionRow], PositionTotals]:
    """按指定用户与业务日查询持仓，默认返回各渠道的未清仓行。"""
    instant = as_of or timezone.now()
    ledger = load_ledger(user, today or timezone.localdate(instant, timezone=SHANGHAI))
    return value_ledger(ledger, group=group, include_zero=include_zero, as_of=instant)


def value_ledger(
    ledger: Ledger,
    *,
    as_of: datetime,
    group: Grouping = "channel",
    include_zero: bool = False,
) -> tuple[list[PositionRow], PositionTotals]:
    """用已载入账本的日期与范围估值，日结和页面查询不重复读取交易。"""
    balances = list(replay_balances(ledger).values())
    if group == "asset":
        balances = group_by_asset(balances)
    return value_positions(ledger, balances, as_of=as_of, include_zero=include_zero)


def value_positions(
    ledger: Ledger,
    balances: list[Balance],
    *,
    as_of: datetime,
    history: MarketHistory | None = None,
    include_zero: bool = False,
) -> tuple[list[PositionRow], PositionTotals]:
    """Value the current pools using only the opening entries and cash events for this close."""
    market = load_marks(
        balances, ledger.day, as_of=valuation_instant(ledger.day, as_of), history=history
    )
    rows, totals = _value_balances(ledger, balances, market)
    total_value = sum((row.market_value or ZERO for row in rows if row.shares > 0), ZERO)
    for row in rows:
        row.weight = percentage(row.market_value, total_value)
    rows.sort(key=lambda r: r.market_value or ZERO, reverse=True)
    return [row for row in rows if include_zero or row.shares > 0], totals
