"""Atomic daily settlement and backfill shared by scheduled and interactive callers."""

import datetime as dt
import heapq
from collections.abc import Iterable, Iterator
from contextlib import closing, contextmanager
from decimal import Decimal
from fractions import Fraction
from typing import TypedDict

from django.contrib.auth.models import User
from django.db import DataError, connection, transaction
from django.db.models import Exists, OuterRef, Q, QuerySet
from django.utils import timezone

from accounts.locks import lock_user
from market_data.models import AssetPrice, FxRate
from market_data.services.quotes import QuoteBatch, lock_market_data
from portfolio.domain.ledger import CENT, ZERO, Ledger, load_ledger
from portfolio.domain.position import PositionTotals, calculate_positions
from portfolio.domain.price_changes import FxChange, PriceChange
from portfolio.domain.valuation import (
    OpeningMark,
    QuoteGaps,
    ValuationMark,
    opening_value,
    settlement_cutoff,
)
from portfolio.models import (
    DailySnapshot,
    DependencyScope,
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
                historical = load_ledger(user, d)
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


def _refresh_return(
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


def _previous_snapshot(snap: DailySnapshot) -> DailySnapshot | None:
    return (
        DailySnapshot.objects.filter(user_id=snap.user_id, date__lt=snap.date, pending_close=False)
        .order_by("-date")
        .first()
    )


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
    ).order_by("date")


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
        for mark in valuation:
            yield day, mark
        for target, part in inputs.items():
            for mark in part["openings"]:
                yield dt.date.fromisoformat(target), mark


@transaction.atomic
def repair_stored_quotes(user: User, day: dt.date) -> None:
    """Resolve outstanding indexed quotes already available locally before fetching more."""
    indexed = _indexed_stored_quotes(user, day)
    if not indexed.exists():
        return
    lock_market_data(writing=True)
    affected: dict[tuple[int, dt.date], bool] = {}
    for snap in indexed.iterator():
        revalue = any(_stored_mark_advances(snap.date, mark) for mark in snap.valuation_inputs)
        if revalue or any(
            _stored_mark_advances(dt.date.fromisoformat(target), mark)
            for target, part in snap.return_inputs.items()
            for mark in part["openings"]
        ):
            affected[(user.pk, snap.date)] = revalue
    _refresh_affected(affected)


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
    for target, part in snap.return_inputs.items():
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
        snap = DailySnapshot.objects.get(user_id=user_id, date=day)
        previous = _previous_snapshot(snap)
        if revalue:
            _repair_valuation(snap, changes)
        if changes:
            _revise_openings(snap, previous, changes)
        _refresh_return(snap, previous, snap.return_inputs)
        if revalue and not snap.pending_close:
            for key in _dependent_returns(user_id, day):
                if key not in affected:
                    affected[key] = False
                    heapq.heappush(pending, key)


def lock_snapshot_book(user: User) -> None:
    """Serialize settlement and clearing against quote repairs, then against book writes."""
    lock_market_data(writing=False)
    lock_user(user.pk)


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
    _refresh_return(snapshot, previous, inputs)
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
        lock_market_data(writing=False, database=guard)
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


def repair_changed_quotes(*, batch: QuoteBatch, **_kwargs: object) -> None:
    """Revalue affected snapshots before the quote transaction commits."""
    affected: dict[tuple[int, dt.date], bool] = {}
    revisions: list[QuoteChange] = []

    def add(user_id: int, day: dt.date, scope: str) -> None:
        key = (user_id, day)
        affected[key] = affected.get(key, False) or scope == DependencyScope.VALUATION

    for price in batch.prices:
        if price.source == AssetPrice.Source.MANUAL:
            revisions.append(PriceChange(price))
        if batch.deleted:
            continue
        deps = SnapshotPriceDependency.objects.filter(
            asset_id=price.asset_id, kind=price.kind, date=price.date
        )
        for user_id, day, scope in deps.values_list("snapshot__user_id", "snapshot__date", "scope"):
            add(user_id, day, scope)
    for rate in batch.rates:
        if rate.source == FxRate.Source.MANUAL:
            revisions.append(FxChange(rate))
        else:
            for user_id, day, scope in _fx_dependents(rate):
                add(user_id, day, scope)
    _refresh_affected(affected, tuple(revisions))
