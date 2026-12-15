"""Atomic daily settlement and backfill shared by scheduled and interactive callers."""

import datetime as dt
import heapq
from collections.abc import Iterable, Iterator
from contextlib import closing, contextmanager
from dataclasses import dataclass, field
from decimal import Decimal
from fractions import Fraction
from typing import TypedDict

from django.contrib.auth.models import User
from django.db import DataError, connection, transaction
from django.db.backends.base.base import BaseDatabaseWrapper
from django.db.models import Exists, OuterRef, Q, QuerySet
from django.utils import timezone

from portfolio.domain.ledger import CENT, ZERO, Ledger, load_ledger
from portfolio.domain.ledger_writes import lock_book
from portfolio.domain.position import PositionTotals, calculate_positions
from portfolio.domain.price_changes import FxChange, PriceChange
from portfolio.domain.valuation import (
    FxKey,
    OpeningMark,
    PriceKey,
    QuoteGaps,
    ValuationMark,
    opening_value,
    settlement_cutoff,
)
from portfolio.models import (
    Asset,
    AssetPrice,
    DailySnapshot,
    DependencyScope,
    FxRate,
    SnapshotFxDependency,
    SnapshotPriceDependency,
    Transaction,
)

# daily_gain_reason 的文案（最多 64 字符，见 DailySnapshot.daily_gain_reason）
# 前端会原样展示在「今日涨跌」的 -- 下方，因此保持简短。
REASON_OPENING = "初始持仓缺少估值价格或汇率"
REASON_TRANSFER = "当日发生转移，涨跌不计算"
REASON_INTERVAL_TRANSFER = "两次快照间发生转移，涨跌不计算"
REASON_MISSING_PRICE = "当日缺价格，涨跌无法计算"
REASON_MISSING_FX = "当日缺汇率，涨跌无法计算"
REASON_NO_PREVIOUS = "缺少前一日快照"
REASON_PREV_INCOMPLETE = "前一日快照缺数据"
REASON_LEGACY_UNKNOWN = "旧快照缺少逐日资金记录，请重算区间"
LEGACY_RETURN_GAPS = (REASON_PREV_INCOMPLETE, REASON_OPENING)
type QuoteChange = PriceChange | FxChange


class DayInputs(TypedDict):
    """Dated terms of the return formula, independent of which snapshot precedes it."""

    flow: str
    transfer: bool
    openings: list[OpeningMark]


def _freeze_inputs(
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
                historical = load_ledger(user, d, recorded_by=ledger.recorded_by)
                marks = calculate_positions(
                    user, d, group="asset", ledger=historical, as_of=settlement_cutoff(d)
                )[1]
            openings = marks.opening_marks
        result[str(d)] = DayInputs(
            flow=str(flows.get(d, ZERO)), transfer=d in transfers, openings=openings
        )
    return result


def _repair_opening(mark: OpeningMark, day: dt.date) -> None:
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
    if mark["needs_fx"]:
        rate = (
            FxRate.objects.filter(base=mark["currency"], quote="CNY", date__lte=day)
            .order_by("-date")
            .first()
        )
        if rate and (not mark["rate_date"] or str(rate.date) > str(mark["rate_date"])):
            mark["rate_date"] = str(rate.date)
            mark["rate"] = str(rate.rate)
            mark["needs_fx"] = rate.date < day


def _collect_gaps(gaps: QuoteGaps, mark: OpeningMark, day: dt.date) -> None:
    gaps.prices.update(
        (mark["asset"], mark["kind"], dt.date.fromisoformat(d)) for d in mark["price_days"]
    )
    if mark["needs_fx"]:
        gaps.rates.add((mark["currency"], "CNY", day))


def _calculate_return(
    snap: DailySnapshot,
    previous: DailySnapshot | None,
    inputs: dict[str, DayInputs],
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
            _repair_opening(mark, day)
            _collect_gaps(gaps, mark, day)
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


def _apply_return(
    snap: DailySnapshot,
    previous: DailySnapshot | None,
    inputs: dict[str, DayInputs],
) -> None:
    gaps = _calculate_return(snap, previous, inputs)
    gaps.include(_previous_gaps(previous))
    snap.save(update_fields=["daily_gain", "daily_gain_pct", "daily_gain_reason", "return_inputs"])
    _save_gaps(snap, DependencyScope.BASELINE, gaps)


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
        inputs = _freeze_inputs(user, ledger, totals, latest)
        _calculate_return(snap, latest, inputs)
    return (
        str(snap.daily_gain) if snap.daily_gain is not None else None,
        str(snap.daily_gain_pct) if snap.daily_gain_pct is not None else None,
        snap.daily_gain_reason or None,
    )


def _market_data_lock(*, writing: bool, database: BaseDatabaseWrapper = connection) -> None:
    """Prevent a backfill passing between a settlement's quote read and dependency insert."""
    # The same transaction-level lock is shared by all daily settlements; only a quote
    # batch holds it exclusively. Acquire before any account/row locks on both paths.
    function = "pg_advisory_xact_lock" if writing else "pg_advisory_xact_lock_shared"
    with database.cursor() as cursor:
        cursor.execute(f"SELECT {function}(18493, 1)")


def _previous_gaps(previous: DailySnapshot | None) -> QuoteGaps:
    if previous is None:
        return QuoteGaps()
    valuation = {"scope": DependencyScope.VALUATION}
    return QuoteGaps(
        set(
            previous.price_dependencies.filter(**valuation).values_list("asset_id", "kind", "date")
        ),
        set(previous.fx_dependencies.filter(**valuation).values_list("base", "quote", "date")),
    )


def _save_gaps(snapshot: DailySnapshot, scope: str, gaps: QuoteGaps) -> None:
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


def _recover_legacy_positions(
    snap: DailySnapshot,
) -> tuple[Ledger, PositionTotals] | None:
    """Validate the old book, then return marks under the product's disclosure rules."""
    # A later backdated insert is identifiable. A later edit to a pre-existing
    # transaction has no version history and cannot safely reconstruct its old units.
    existing = Transaction.objects.filter(user_id=snap.user_id, created_at__lte=snap.created_at)
    if existing.filter(updated_at__gt=snap.created_at).exists():
        return None
    ledger = load_ledger(snap.user, snap.date, recorded_by=snap.created_at)
    if snap.daily_gain_reason in (REASON_INTERVAL_TRANSFER, REASON_OPENING):
        # A missing/deleted event may leave aggregate balances unchanged. The old
        # reason proves one existed somewhere in its original (unsplit) interval.
        original_previous = (
            DailySnapshot.objects.filter(
                user_id=snap.user_id, date__lt=snap.date, created_at__lte=snap.created_at
            )
            .order_by("-date")
            .values_list("date", flat=True)
            .first()
        )
        kinds = (
            (Transaction.Type.OPENING_BALANCE,)
            if snap.daily_gain_reason == REASON_OPENING
            else (Transaction.Type.TRANSFER_OUT, Transaction.Type.TRANSFER_IN)
        )
        start = original_previous or dt.date.min
        if not any(
            event.order.type in kinds
            and start < event.day
            and (snap.daily_gain_reason == REASON_OPENING or event.day < snap.date)
            for event in ledger.settlements
        ):
            return None
    rows, totals = calculate_positions(
        snap.user, snap.date, group="asset", ledger=ledger, legacy_prices=True
    )
    # Old settlements only counted missing FX when the row already had a price.
    old_missing_fx = sum(r.latest_price is not None and r.valuation_fx_rate is None for r in rows)
    if snap.missing_fx not in {old_missing_fx, totals.missing_fx}:
        return None
    if (
        snap.missing_price,
        snap.total_market_value,
        snap.remaining_cost,
        snap.holding_gain,
        snap.realized_gain,
        snap.in_transit,
        snap.net_inflow,
    ) != (
        totals.missing_price,
        totals.market_value,
        totals.remaining_cost,
        totals.holding_gain,
        totals.realized_gain,
        ledger.in_transit.quantize(CENT),
        ledger.net_inflow.quantize(CENT),
    ):
        return None
    # Only reconciled source data leave this function. The old non-expiring marks
    # must never enter either the valuation or an opening-day return adjustment.
    _, current = calculate_positions(snap.user, snap.date, group="asset", ledger=ledger)
    return ledger, current


def _previous_snapshot(snap: DailySnapshot) -> DailySnapshot | None:
    return (
        DailySnapshot.objects.filter(user_id=snap.user_id, date__lt=snap.date, pending_close=False)
        .order_by("-date")
        .first()
    )


def _restore_legacy_snapshot(
    snap: DailySnapshot, totals: PositionTotals, inputs: dict[str, DayInputs]
) -> bool:
    """Restore closing and opening marks together; indicate whether the next base needs refresh."""
    changed_base = (snap.total_market_value, snap.missing_price, snap.missing_fx) != (
        totals.market_value,
        totals.missing_price,
        totals.missing_fx,
    )
    if snap.return_inputs is None:
        if snap.daily_gain_reason == REASON_TRANSFER:
            # The old settlement explicitly recorded that this day's return is excluded.
            inputs[str(snap.date)]["transfer"] = True
        snap.return_inputs = inputs
    snap.valuation_inputs = totals.valuation_marks
    snap.total_market_value = totals.market_value
    snap.remaining_cost = totals.remaining_cost
    snap.holding_gain = totals.holding_gain
    snap.missing_price = totals.missing_price
    snap.missing_fx = totals.missing_fx
    snap.save(
        update_fields=[
            "return_inputs",
            "valuation_inputs",
            "total_market_value",
            "remaining_cost",
            "holding_gain",
            "missing_price",
            "missing_fx",
        ]
    )
    _save_gaps(snap, DependencyScope.VALUATION, totals.valuation_gaps)
    return changed_base or bool(totals.valuation_marks)


def _matches_quote(
    mark: OpeningMark, day: dt.date, prices: set[PriceKey], rates: set[FxKey]
) -> bool:
    if any(
        (mark["asset"], mark["kind"], dt.date.fromisoformat(d)) in prices
        for d in mark["price_days"]
    ):
        return True
    last_rate = dt.date.fromisoformat(mark["rate_date"]) if mark["rate_date"] else None
    return mark["needs_fx"] and any(
        base == mark["currency"]
        and quote == "CNY"
        and received <= day
        and (last_rate is None or last_rate < received)
        for base, quote, received in rates
    )


def _legacy_missing_snapshots() -> QuerySet[DailySnapshot]:
    return (
        DailySnapshot.objects.filter(
            Q(missing_price__gt=0)
            | Q(missing_fx__gt=0)
            | Q(daily_gain_reason__in=LEGACY_RETURN_GAPS),
            valuation_inputs__isnull=True,
        )
        .select_related("user")
        .order_by("user_id", "date")
    )


def _legacy_quote_inputs(
    snap: DailySnapshot,
) -> tuple[PositionTotals, dict[str, DayInputs], list[tuple[dt.date, OpeningMark]]] | None:
    evidence = _recover_legacy_positions(snap)
    if evidence is None:
        return None
    ledger, totals = evidence
    inputs = _freeze_inputs(snap.user, ledger, totals, _previous_snapshot(snap))
    marks: list[tuple[dt.date, OpeningMark]] = [(snap.date, m) for m in totals.valuation_marks]
    marks.extend(
        (dt.date.fromisoformat(day), m) for day, parts in inputs.items() for m in parts["openings"]
    )
    return totals, inputs, marks


def _stored_mark_advances(day: dt.date, mark: OpeningMark) -> bool:
    """Compare with the frozen mark, including source date when the numeric value is equal."""
    candidate = mark.copy()
    _repair_opening(candidate, day)
    return candidate != mark


def _indexed_stored_quotes(user: User, day: dt.date) -> QuerySet[DailySnapshot]:
    """Limit local repair to the requesting book's indexed price days or newly available rates."""
    pending_prices = SnapshotPriceDependency.objects.filter(
        snapshot__user=user,
        snapshot__date__lte=day,
    ).filter(
        Exists(
            AssetPrice.objects.filter(
                asset_id=OuterRef("asset_id"),
                kind=OuterRef("kind"),
                date=OuterRef("date"),
            )
        )
    )
    pending_fx = SnapshotFxDependency.objects.filter(
        snapshot__user=user,
        snapshot__date__lte=day,
    ).filter(
        Exists(
            FxRate.objects.filter(
                base=OuterRef("base"),
                quote=OuterRef("quote"),
                date__lte=OuterRef("date"),
                created_at__gte=OuterRef("snapshot__created_at"),
            )
        )
    )
    return DailySnapshot.objects.filter(
        Q(pk__in=pending_prices.values("snapshot_id")) | Q(pk__in=pending_fx.values("snapshot_id")),
        user=user,
        valuation_inputs__isnull=False,
    ).order_by("date")


@dataclass
class HistoricalGaps(QuoteGaps):
    """Keep each unindexed valuation's alternative dates together for sync reporting."""

    marks: list[tuple[dt.date, OpeningMark]] = field(default_factory=list)


def pending_price_marks(
    user: User, asset_id: int, kind: str, days: set[dt.date]
) -> Iterator[tuple[dt.date, OpeningMark]]:
    """Return frozen marks whose alternative quote days intersect the requested gaps."""
    pending = SnapshotPriceDependency.objects.filter(
        snapshot__user=user, asset_id=asset_id, kind=kind, date__in=days
    )
    for day, valuation, inputs in DailySnapshot.objects.filter(
        pk__in=pending.values("snapshot_id")
    ).values_list("date", "valuation_inputs", "return_inputs"):
        for mark in valuation or ():
            yield day, mark
        if inputs and "legacy" not in inputs:
            for target, part in inputs.items():
                for mark in part["openings"]:
                    yield dt.date.fromisoformat(target), mark


@transaction.atomic
def prepare_quote_gaps(user: User, day: dt.date) -> HistoricalGaps:
    """Apply existing quotes to verifiable historical marks and return unindexed omissions."""
    gaps = HistoricalGaps()
    candidates = _legacy_missing_snapshots().filter(user=user, date__lte=day)
    indexed = _indexed_stored_quotes(user, day)
    if not candidates.exists() and not indexed.exists():
        return gaps
    _market_data_lock(writing=True)
    affected: dict[tuple[int, dt.date], bool] = {}
    for snap in indexed.iterator():
        revalue = any(
            _stored_mark_advances(snap.date, mark) for mark in (snap.valuation_inputs or ())
        )
        inputs = snap.return_inputs or {}
        if revalue or (
            "legacy" not in inputs
            and any(
                _stored_mark_advances(dt.date.fromisoformat(target), mark)
                for target, part in inputs.items()
                for mark in part["openings"]
            )
        ):
            affected[(user.pk, snap.date)] = revalue
    for snap in candidates.iterator():
        evidence = _legacy_quote_inputs(snap)
        if evidence is None:
            continue
        totals, inputs, marks = evidence
        if any(_stored_mark_advances(target, mark) for target, mark in marks):
            affected[(user.pk, snap.date)] = _restore_legacy_snapshot(snap, totals, inputs)
        else:
            for target, mark in marks:
                _collect_gaps(gaps, mark, target)
                if mark["price_days"]:
                    gaps.marks.append((target, mark))
    _refresh_affected(affected)
    return gaps


def _recover_quote_dependencies(
    prices: list[AssetPrice], rates: list[FxRate], affected: dict[tuple[int, dt.date], bool]
) -> None:
    """Discover old unindexed holes touched by this input, before revaluing any account."""
    if not prices and not rates:
        return
    price_keys = {(p.asset_id, p.kind, p.date) for p in prices}
    revisions: list[QuoteChange] = [
        PriceChange(p) for p in prices if p.source == AssetPrice.Source.MANUAL
    ]
    revisions.extend(FxChange(r) for r in rates if r.source == FxRate.Source.MANUAL)
    fx_keys = {(r.base, r.quote, r.date) for r in rates}
    # Narrow the candidate set by ledger owner and the earliest source date. A
    # recovered dependency must still match the precise asset/kind/day or FX pair.
    relevant = Q(asset_id__in={p.asset_id for p in prices}) | Q(
        asset__currency__in={r.base for r in rates if r.quote == "CNY"}
    )
    users = Transaction.objects.filter(relevant).order_by().values("user_id")
    first_day = min([p.date for p in prices] + [r.date for r in rates])
    candidates = _legacy_missing_snapshots().filter(date__gte=first_day, user_id__in=users)
    for snap in candidates.iterator():
        evidence = _legacy_quote_inputs(snap)
        if evidence is None:
            continue
        totals, inputs, marks = evidence
        if not any(
            _matches_quote(mark, day, price_keys, fx_keys)
            or any(change.covers(day, mark) for change in revisions)
            for day, mark in marks
        ):
            continue
        affected[(snap.user_id, snap.date)] = _restore_legacy_snapshot(snap, totals, inputs)


def _known_legacy_reason(snap: DailySnapshot, previous: DailySnapshot | None) -> str:
    """Keep a provable NULL reason when the original capital movements cannot be recovered."""
    if snap.daily_gain_reason in (REASON_TRANSFER, REASON_LEGACY_UNKNOWN):
        return snap.daily_gain_reason
    same_interval = previous is None or previous.created_at <= snap.created_at
    if snap.daily_gain_reason in (REASON_INTERVAL_TRANSFER, REASON_OPENING):
        return snap.daily_gain_reason if same_interval else REASON_LEGACY_UNKNOWN
    if snap.missing_price or snap.missing_fx:
        return REASON_MISSING_PRICE if snap.missing_price else REASON_MISSING_FX
    if previous is None:
        return REASON_NO_PREVIOUS
    if previous.missing_price or previous.missing_fx:
        return REASON_PREV_INCOMPLETE
    return REASON_LEGACY_UNKNOWN


def _refresh_return(snapshot: DailySnapshot, previous: DailySnapshot | None) -> None:
    inputs = snapshot.return_inputs
    if inputs is not None and "legacy" not in inputs:
        _apply_return(snapshot, previous, inputs)
        return

    # The aggregate alone certifies the original interval. Splitting it requires
    # the dated amounts that were reconciled to that gain at migration.
    legacy = inputs["legacy"] if inputs else None
    if legacy and previous:
        original = legacy.get("previous_date")
        unchanged = (
            str(previous.date) == original
            if original
            else previous.created_at <= snapshot.created_at
        )
        amounts = {str(snapshot.date): legacy["adjustment"]} if unchanged else None
        if original and str(previous.date) > original:
            amounts = legacy.get("daily_adjustments")
        if amounts is not None:
            terms = {
                d: DayInputs(flow=amount, transfer=False, openings=[])
                for d, amount in amounts.items()
            }
            _apply_return(snapshot, previous, terms)
            snapshot.return_inputs = inputs
            snapshot.save(update_fields=["return_inputs"])
            return
    snapshot.daily_gain = snapshot.daily_gain_pct = None
    snapshot.daily_gain_reason = _known_legacy_reason(snapshot, previous)
    snapshot.save(update_fields=["daily_gain", "daily_gain_pct", "daily_gain_reason"])
    _save_gaps(snapshot, DependencyScope.BASELINE, _previous_gaps(previous))


def _contribution(mark: ValuationMark) -> tuple[Decimal, Decimal, Decimal, int, int]:
    """Reproduce the asset/venue row rounding of the original settlement."""
    price, rate = mark["price"], mark["rate"]
    if price is None or rate is None:
        return ZERO, ZERO, ZERO, int(price is None), int(rate is None)
    value = Decimal(price) * Decimal(rate) * Decimal(mark["shares"])
    cost = Decimal(mark["cost"])
    return value.quantize(CENT), cost.quantize(CENT), (value - cost).quantize(CENT), 0, 0


def _repair_valuation(snapshot: DailySnapshot, changes: Iterable[QuoteChange]) -> None:
    """Apply only outstanding quotes to the units and costs recorded at settlement."""
    pending = []
    gaps = QuoteGaps()
    if snapshot.valuation_inputs is None:
        # The legacy schema stored no exposures. Keep frozen valuation totals until
        # explicit range settlement can recapture them from the user's ledger.
        return
    for mark in snapshot.valuation_inputs:
        before = _contribution(mark)
        for change in changes:
            change.revise(snapshot.date, mark)
        _repair_opening(mark, snapshot.date)
        after = _contribution(mark)
        snapshot.total_market_value += after[0] - before[0]
        snapshot.remaining_cost += after[1] - before[1]
        snapshot.holding_gain += after[2] - before[2]
        snapshot.missing_price += after[3] - before[3]
        snapshot.missing_fx += after[4] - before[4]
        if mark["price_days"] or mark["needs_fx"]:
            pending.append(mark)
            _collect_gaps(gaps, mark, snapshot.date)
    snapshot.valuation_inputs = pending
    snapshot.save(
        update_fields=[
            "total_market_value",
            "remaining_cost",
            "holding_gain",
            "missing_price",
            "missing_fx",
            "valuation_inputs",
        ]
    )
    _save_gaps(snapshot, DependencyScope.VALUATION, gaps)


def _dependent_returns(user_id: int, day: dt.date) -> Iterator[tuple[int, dt.date]]:
    """Previews share the same base through the first subsequent final close."""
    later = (
        DailySnapshot.objects.filter(user_id=user_id, date__gt=day)
        .order_by("date")
        .values_list("date", "pending_close")
    )
    for successor, pending_close in later.iterator(chunk_size=16):
        yield user_id, successor
        if not pending_close:
            break


def _revise_openings(
    snap: DailySnapshot, previous: DailySnapshot | None, changes: Iterable[QuoteChange]
) -> None:
    inputs = snap.return_inputs
    if not inputs or "legacy" in inputs:
        return
    for target, part in inputs.items():
        day = dt.date.fromisoformat(target)
        if previous and day <= previous.date:
            continue
        for mark in part["openings"]:
            for change in changes:
                change.revise(day, mark)


def _refresh_affected(
    affected: dict[tuple[int, dt.date], bool], changes: tuple[QuoteChange, ...] = ()
) -> None:
    """Refresh in date order, passing a changed valuation or dependency to its next return."""
    for change in changes:
        change.collect(affected)
    pending = list(affected)
    heapq.heapify(pending)
    while pending:
        user_id, day = heapq.heappop(pending)
        revalue = affected.pop((user_id, day))
        snap = DailySnapshot.objects.select_related("user").get(user_id=user_id, date=day)
        previous = _previous_snapshot(snap)
        restore_marks = (
            snap.missing_price or snap.missing_fx or snap.daily_gain_reason in LEGACY_RETURN_GAPS
        )
        restore_return = snap.return_inputs is None and snap.daily_gain_reason in (
            REASON_INTERVAL_TRANSFER,
            REASON_NO_PREVIOUS,
        )
        if snap.valuation_inputs is None and (restore_marks or restore_return):
            evidence = _recover_legacy_positions(snap)
            if evidence is not None:
                ledger, totals = evidence
                inputs = _freeze_inputs(snap.user, ledger, totals, previous)
                if restore_marks:
                    revalue |= _restore_legacy_snapshot(snap, totals, inputs)
                else:
                    # A changed interval may move a transfer to its predecessor or
                    # give the old first snapshot a baseline. Keep its closing value.
                    snap.return_inputs = inputs
        if revalue:
            _repair_valuation(snap, changes)
        if changes:
            _revise_openings(snap, previous, changes)
        _refresh_return(snap, previous)
        if revalue and not snap.pending_close:
            for key in _dependent_returns(user_id, day):
                if key not in affected:
                    affected[key] = False
                    heapq.heappush(pending, key)


def lock_snapshot_book(user: User) -> None:
    """Serialize settlement and clearing against quote repairs, then against book writes."""
    _market_data_lock(writing=False)
    lock_book(user.pk)


def _write_snapshot(
    user: User, day: dt.date, previous: DailySnapshot | None
) -> tuple[DailySnapshot, bool]:
    cutoff = settlement_cutoff(day)
    # Use closing disclosure rules even for an intraday preview, but reread
    # the ledger at the scheduled close before accepting it as a return base.
    pending_close = timezone.now() < cutoff
    ledger = load_ledger(user, day)
    _, totals = calculate_positions(user, day, group="asset", ledger=ledger, as_of=cutoff)
    snapshot, created = DailySnapshot.objects.update_or_create(
        user=user,
        date=day,
        defaults={
            "pending_close": pending_close,
            "total_market_value": totals.market_value,
            "remaining_cost": totals.remaining_cost,
            "holding_gain": totals.holding_gain,
            "realized_gain": totals.realized_gain,
            "in_transit": ledger.in_transit.quantize(CENT),
            "net_inflow": ledger.net_inflow.quantize(CENT),
            "missing_price": totals.missing_price,
            "missing_fx": totals.missing_fx,
            "valuation_inputs": totals.valuation_marks,
        },
    )
    _save_gaps(snapshot, DependencyScope.VALUATION, totals.valuation_gaps)
    inputs = _freeze_inputs(user, ledger, totals, previous)
    _apply_return(snapshot, previous, inputs)
    return snapshot, created


@transaction.atomic
def settle_day(user: User, day: dt.date, *, force: bool = False) -> bool:
    """Store valuation, frozen difference inputs and pending quotes in one transaction."""
    lock_snapshot_book(user)
    snapshots = DailySnapshot.objects.filter(user=user)
    existing = snapshots.filter(date=day).only("pending_close").first()
    if existing and not force:
        if not existing.pending_close or timezone.now() < settlement_cutoff(day):
            return False
    previous = snapshots.filter(date__lt=day, pending_close=False).order_by("-date").first()
    snap, created = _write_snapshot(user, day, previous)
    if not snap.pending_close and (created or (existing and existing.pending_close)):
        _refresh_affected(dict.fromkeys(_dependent_returns(user.pk, day), False))
    return True


class SkippedDay(TypedDict):
    """A date that could not be settled and its user-facing explanation."""

    date: dt.date
    reason: str


class RecalculateResult(TypedDict):
    """Outcome for every day in the confirmed interval."""

    recalculated: list[dt.date]
    skipped: list[SkippedDay]
    total: int


@contextmanager
def _range_transaction(user: User) -> Iterator[None]:
    """Pin the read version *after* any competing settlement or quote batch commits."""
    # Lock acquisition itself takes an MVCC snapshot. On one REPEATABLE READ
    # connection, waiting for a quote batch could then miss both its price and
    # its chance to repair our dependencies. Keep the guards on a separate
    # short-lived connection until the replay commits. NO KEY UPDATE serializes
    # book writers while allowing the replay's own snapshot foreign keys.
    with closing(connection.copy()) as guard:
        guard.set_autocommit(False)
        _market_data_lock(writing=False, database=guard)
        with guard.cursor() as cursor:
            cursor.execute("SELECT id FROM auth_user WHERE id = %s FOR NO KEY UPDATE", [user.pk])
        with transaction.atomic(durable=True):
            with connection.cursor() as cursor:
                cursor.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
            yield


def recalculate_range(user: User, start: dt.date, end: dt.date) -> RecalculateResult:
    """Replay the selected book in order, leaving the successor outside the range frozen."""
    with _range_transaction(user):
        return _recalculate_days(user, start, end)


def _recalculate_days(user: User, start: dt.date, end: dt.date) -> RecalculateResult:
    previous = (
        DailySnapshot.objects.filter(user=user, date__lt=start, pending_close=False)
        .order_by("-date")
        .first()
    )
    total = (end - start).days + 1
    days = [start + dt.timedelta(days=offset) for offset in range(total)]
    result = RecalculateResult(recalculated=[], skipped=[], total=total)
    for offset, day in enumerate(days):
        try:
            with transaction.atomic():
                previous, _ = _write_snapshot(user, day, previous)
        except (DataError, ArithmeticError):
            # Roll back the failed day, including its dependencies. Later days
            # cannot use a freshly recalculated predecessor until this is fixed.
            result["skipped"].append({"date": day, "reason": "该日结算数据超出可计算或存储范围"})
            for later in days[offset + 1 :]:
                result["skipped"].append(
                    {"date": later, "reason": f"{day} 未能重算，缺少更新的基准"}
                )
            break
        result["recalculated"].append(day)
    return result


def _fx_dependents(rate: FxRate) -> Iterable[tuple[int, dt.date, str]]:
    """Skip valuation dates that already had a closer reference rate."""
    later_rate = (
        FxRate.objects.filter(base=rate.base, quote=rate.quote, date__gt=rate.date)
        .order_by("date")
        .values_list("date", flat=True)
        .first()
    )
    deps = SnapshotFxDependency.objects.filter(
        base=rate.base, quote=rate.quote, date__gte=rate.date
    )
    if later_rate is not None:
        deps = deps.filter(date__lt=later_rate)
    return deps.values_list("snapshot__user_id", "snapshot__date", "scope")


def _update_quote(record: AssetPrice | FxRate, incoming: AssetPrice | FxRate, field: str) -> bool:
    """Apply manual precedence; a provenance-only update does not invalidate valuation."""
    source, value = incoming.source, getattr(incoming, field)
    if record.source == "manual" and source != "manual":
        return False
    changed = getattr(record, field) != Decimal(value)
    if changed or record.source != source or record.provider != incoming.provider:
        setattr(record, field, value)
        record.source = source
        record.provider = incoming.provider
        record.save(update_fields=[field, "source", "provider"])
    return changed


@transaction.atomic
def store_quotes(*, prices: Iterable[AssetPrice] = (), rates: Iterable[FxRate] = ()) -> int:
    """Ingest validated automatic or manual quotes and revalue dependent dates in order.

    Older FX quotes can fill a hole on any later valuation date. Complete snapshots
    have no matching dependencies. Manual quotes win on a duplicate key.
    """
    changed = 0
    _market_data_lock(writing=True)
    price_batch, rate_batch = list(prices), list(rates)
    affected: dict[tuple[int, dt.date], bool] = {}
    revisions: list[QuoteChange] = []
    _recover_quote_dependencies(price_batch, rate_batch, affected)

    def add(user_id: int, day: dt.date, scope: str) -> None:
        key = (user_id, day)
        affected[key] = affected.get(key, False) or scope == DependencyScope.VALUATION

    for price in price_batch:
        key = {"asset_id": price.asset_id, "kind": price.kind, "date": price.date}
        record, created = AssetPrice.objects.get_or_create(
            **key,
            defaults={"price": price.price, "source": price.source, "provider": price.provider},
        )
        # Automatic price synchronisation only inserts missing (asset, kind, date) keys.
        if not created and (
            price.source == AssetPrice.Source.AUTO or not _update_quote(record, price, "price")
        ):
            continue
        changed += 1
        if price.source == AssetPrice.Source.MANUAL:
            revisions.append(PriceChange(price))
        for user_id, day, scope in SnapshotPriceDependency.objects.filter(**key).values_list(
            "snapshot__user_id", "snapshot__date", "scope"
        ):
            add(user_id, day, scope)

    for rate in rate_batch:
        record_fx, created = FxRate.objects.get_or_create(
            base=rate.base,
            quote=rate.quote,
            date=rate.date,
            defaults={"rate": rate.rate, "source": rate.source, "provider": rate.provider},
        )
        if not created and not _update_quote(record_fx, rate, "rate"):
            continue
        changed += 1
        if rate.source == FxRate.Source.MANUAL:
            revisions.append(FxChange(rate))
            continue
        for user_id, day, scope in _fx_dependents(rate):
            add(user_id, day, scope)

    _refresh_affected(affected, tuple(revisions))
    return changed


class AutomaticPriceError(Exception):
    """An automatically supplied observation cannot be removed manually."""


@transaction.atomic
def delete_manual_price(*, asset: Asset, kind: str, date: dt.date) -> None:
    """Remove a manual quote and restore prior marks or missing-price dependencies."""
    _market_data_lock(writing=True)
    price = AssetPrice.objects.select_for_update().get(asset=asset, kind=kind, date=date)
    if price.source != AssetPrice.Source.MANUAL:
        raise AutomaticPriceError
    affected: dict[tuple[int, dt.date], bool] = {}
    _recover_quote_dependencies([price], [], affected)
    price.delete()
    _refresh_affected(affected, (PriceChange(price),))


class AutomaticRateError(Exception):
    """Only manual rates can be deleted from the shared currency history."""


@transaction.atomic
def delete_manual_rate(*, base: str, quote: str, date: dt.date) -> None:
    """Remove a manual rate under the quote lock and reselect provisional valuations."""
    _market_data_lock(writing=True)
    rate = FxRate.objects.select_for_update().get(base=base, quote=quote, date=date)
    if rate.source != FxRate.Source.MANUAL:
        raise AutomaticRateError
    affected: dict[tuple[int, dt.date], bool] = {}
    _recover_quote_dependencies([], [rate], affected)
    rate.delete()
    _refresh_affected(affected, (FxChange(rate),))
