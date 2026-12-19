"""按日冻结收支和估值依据，计算区间收益并登记行情缺口。"""

import datetime as dt
from decimal import Decimal
from fractions import Fraction
from typing import TypedDict

from django.contrib.auth.models import User

from market_data.models import AssetPrice, FxRate
from portfolio.domain.position import PositionTotals, value_ledger
from portfolio.domain.valuation import (
    OpeningMark,
    QuoteGaps,
    needs_fx,
    opening_value,
    settlement_cutoff,
)
from snapshots.models import (
    DailySnapshot,
    DependencyScope,
    SnapshotFxDependency,
    SnapshotPriceDependency,
)
from snapshots.quote_uses import index_marks
from transactions.domain.ledger import CENT, ZERO, Ledger, load_ledger
from transactions.models import Transaction

# daily_gain_reason 的文案（最多 64 字符，见 DailySnapshot.daily_gain_reason）
# 前端会原样展示在「今日涨跌」的 -- 下方，因此保持简短。
REASON_OPENING = "初始持仓缺少估值价格或汇率"
REASON_TRANSFER = "当日发生转移，涨跌不计算"
REASON_INTERVAL_TRANSFER = "两次快照间发生转移，涨跌不计算"
REASON_MISSING_PRICE = "当日缺价格，涨跌无法计算"
REASON_MISSING_FX = "当日缺汇率，涨跌无法计算"
REASON_NO_PREVIOUS = "缺少前一日快照"
REASON_PREV_INCOMPLETE = "前一日快照缺数据"


class DayInputs(TypedDict):
    """Dated terms of the return formula, independent of which snapshot precedes it."""

    flow: str
    transfer: bool
    openings: list[OpeningMark]


def freeze_inputs(
    user: User, ledger: Ledger, totals: PositionTotals, previous: DailySnapshot | None
) -> dict[str, DayInputs]:
    """Freeze capital movements and entry-date marks for the covered interval."""
    start = previous.date if previous else dt.date.min
    flows = {d: value for d, value in ledger.investor_flows.items() if d > start}
    flows[ledger.day] = (
        ledger.cash_dividend - ledger.net_inflow.quantize(CENT) - ledger.transfer_fee
    )
    opening_days = set()
    transfers = set()
    for event in ledger.settlements:
        if event.day <= start:
            continue
        if event.order.type == Transaction.Type.OPENING_BALANCE:
            opening_days.add(event.day)
            if event.day != ledger.day:
                # The intervening investor flow subtracted the recorded entry cost.
                # Replace it with the frozen entry-day mark below.
                flows[event.day] = flows.get(event.day, ZERO) + event.amount * event.fx
        if event.order.type in (Transaction.Type.TRANSFER_OUT, Transaction.Type.TRANSFER_IN):
            transfers.add(event.day)
    result: dict[str, DayInputs] = {}
    for d in sorted(flows.keys() | transfers | opening_days):
        openings: list[OpeningMark] = []
        if d in opening_days:
            marks = totals
            if d != ledger.day:
                historical = load_ledger(user, d)
                marks = value_ledger(historical, group="asset", as_of=settlement_cutoff(d))[1]
            openings = marks.opening_marks
        result[str(d)] = DayInputs(
            flow=str(flows.get(d, ZERO)), transfer=d in transfers, openings=openings
        )
    return result


def repair_opening(mark: OpeningMark, day: dt.date) -> None:
    """Update only missing inputs, preserving the frozen quantity and any complete mark."""
    if mark["price_days"]:
        candidate = (
            AssetPrice.objects.filter(
                asset_id=mark["asset"], kind=mark["kind"], date__in=mark["price_days"]
            )
            .order_by("-date")
            .first()
        )
        if candidate:
            mark["price"] = str(candidate.price)
            mark["price_days"] = [d for d in mark["price_days"] if d > str(candidate.date)]
            if not mark["price_days"]:
                mark.pop("awaiting_release", None)
    if mark["needs_fx"]:
        rate = (
            FxRate.objects.filter(base=mark["currency"], quote="CNY", date__lte=day)
            .order_by("-date")
            .first()
        )
        if rate and (not mark["rate_date"] or str(rate.date) > str(mark["rate_date"])):
            mark["rate_date"] = str(rate.date)
            mark["rate"] = str(rate.rate)
            mark["needs_fx"] = needs_fx(mark["currency"], day, rate.date)


def calculate_return(
    snap: DailySnapshot,
    previous: DailySnapshot | None,
    inputs: dict[str, DayInputs],
    *,
    fresh: bool = False,
) -> QuoteGaps:
    """Apply the current predecessor to a frozen valuation and cash adjustments."""
    gaps = QuoteGaps()
    flow = ZERO
    reason = ""
    for day_text, parts in inputs.items():
        day = dt.date.fromisoformat(day_text)
        if previous and day <= previous.date:
            continue
        if parts["transfer"]:
            reason = REASON_TRANSFER if day == snap.date else REASON_INTERVAL_TRANSFER
        flow += Decimal(parts["flow"])
        for mark in parts["openings"]:
            # Fresh range marks already use the latest quotes in the same read snapshot.
            if not fresh:
                repair_opening(mark, day)
            gaps.add_mark(mark, day)
            value = opening_value(mark)
            if value is None:
                reason = reason or REASON_OPENING
            else:
                flow -= value
    if not reason and (snap.missing_price or snap.missing_fx):
        reason = REASON_MISSING_PRICE if snap.missing_price else REASON_MISSING_FX
    if not reason and (not previous or previous.missing_price or previous.missing_fx):
        reason = REASON_PREV_INCOMPLETE if previous else REASON_NO_PREVIOUS
    snap.daily_gain = snap.daily_gain_pct = None
    if not reason and previous is not None:
        base = previous.total_market_value + previous.in_transit
        gain = (snap.total_market_value + snap.in_transit - base + flow).quantize(CENT)
        snap.daily_gain = gain
        if base > 0:
            # Round the exact rational result once (ties to even). One unit of the
            # stored four-place percentage is one millionth of the portfolio's base.
            millionths = round(Fraction(gain) * 1_000_000 / Fraction(base))
            snap.daily_gain_pct = Decimal(millionths).scaleb(-4)
    snap.daily_gain_reason = reason
    snap.return_inputs = inputs
    return gaps


def refresh_return(
    snap: DailySnapshot,
    previous: DailySnapshot | None,
    inputs: dict[str, DayInputs],
) -> None:
    """Persist the daily difference with its opening and prior-day dependencies."""
    fields = ["daily_gain", "daily_gain_pct", "daily_gain_reason", "return_inputs"]
    before = [getattr(snap, name) for name in fields]
    gaps = calculate_return(snap, previous, inputs)
    gaps.include(previous_gaps(previous))
    if before != [getattr(snap, name) for name in fields]:
        fields.append("updated_at")
    # Repair can update an opening mark in place even if the rounded gain is unchanged.
    snap.save(update_fields=fields)
    save_gaps(snap, DependencyScope.BASELINE, gaps)
    # Inserting an intermediate close shortens the interval covered by this
    # return. Earlier imported holdings now belong to the new predecessor.
    if any(part["openings"] for part in inputs.values()):
        if previous:
            snap.quote_uses.filter(date__lte=previous.date).delete()
        index_marks(
            snap,
            (
                (dt.date.fromisoformat(target), mark)
                for target, part in inputs.items()
                if not previous or dt.date.fromisoformat(target) > previous.date
                for mark in part["openings"]
            ),
        )


def current_return(
    user: User, ledger: Ledger, totals: PositionTotals
) -> tuple[str | None, str | None, str | None]:
    """Use today's settled difference, or price today's ledger against the last stored base."""
    if totals.opening_market_value is None:
        return None, None, REASON_OPENING
    if totals.missing_price or totals.missing_fx:
        return None, None, REASON_MISSING_PRICE if totals.missing_price else REASON_MISSING_FX
    latest = (
        DailySnapshot.objects.filter(user=user, date__lte=ledger.day, pending_close=False)
        .order_by("-date")
        .first()
    )
    if latest and latest.date == ledger.day:
        snap = latest
    else:
        snap = DailySnapshot(
            user=user,
            date=ledger.day,
            total_market_value=totals.market_value,
            in_transit=ledger.in_transit.quantize(CENT),
            missing_price=totals.missing_price,
            missing_fx=totals.missing_fx,
        )
        inputs = freeze_inputs(user, ledger, totals, latest)
        calculate_return(snap, latest, inputs)
    return (
        str(snap.daily_gain) if snap.daily_gain is not None else None,
        str(snap.daily_gain_pct) if snap.daily_gain_pct is not None else None,
        snap.daily_gain_reason or None,
    )


def previous_gaps(previous: DailySnapshot | None) -> QuoteGaps:
    """Read valuation dependencies for the first predecessor outside the replay."""
    if previous is None:
        return QuoteGaps()
    valuation = {"scope": DependencyScope.VALUATION}
    return QuoteGaps(
        set(
            previous.price_dependencies.filter(**valuation).values_list("asset_id", "kind", "date")
        ),
        set(previous.fx_dependencies.filter(**valuation).values_list("base", "quote", "date")),
    )


def save_gaps(snapshot: DailySnapshot, scope: str, gaps: QuoteGaps) -> None:
    """Replace dependencies only for the recalculated part of this snapshot."""
    snapshot.price_dependencies.filter(scope=scope).delete()
    snapshot.fx_dependencies.filter(scope=scope).delete()
    SnapshotPriceDependency.objects.bulk_create(
        [
            SnapshotPriceDependency(
                snapshot=snapshot, scope=scope, asset_id=asset_id, kind=kind, date=d
            )
            for asset_id, kind, d in gaps.prices
        ]
    )
    SnapshotFxDependency.objects.bulk_create(
        [
            SnapshotFxDependency(snapshot=snapshot, scope=scope, base=base, quote=quote, date=d)
            for base, quote, d in gaps.rates
        ]
    )
