"""仅对有依赖的快照修正报价，按日期顺序更新后续收益。"""

import datetime as dt
import heapq
from collections.abc import Iterable, Iterator
from decimal import Decimal

from django.contrib.auth.models import User
from django.db import transaction
from django.db.models import Exists, OuterRef, Q, QuerySet

from market_data.models import AssetPrice, FxRate
from market_data.services.quotes import QuoteBatch, lock_market_data
from portfolio.domain.valuation import OpeningMark, QuoteGaps, ValuationMark
from snapshots.models import (
    DailySnapshot,
    DependencyScope,
    SnapshotFxDependency,
    SnapshotPriceDependency,
)
from snapshots.price_changes import FxChange, PriceChange
from snapshots.quote_uses import index_marks
from snapshots.returns import refresh_return, repair_opening, save_gaps
from transactions.domain.ledger import CENT, ZERO

type QuoteChange = PriceChange | FxChange


def _previous_snapshot(snap: DailySnapshot) -> DailySnapshot | None:
    return (
        DailySnapshot.objects.filter(user_id=snap.user_id, date__lt=snap.date, pending_close=False)
        .order_by("-date")
        .first()
    )


def _stored_mark_advances(day: dt.date, mark: OpeningMark) -> bool:
    """Compare with the frozen mark, including source date when the numeric value is equal."""
    candidate = mark.copy()
    repair_opening(candidate, day)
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
    refresh_affected(affected)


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
        repair_opening(mark, snapshot.date)
        after = _contribution(mark)
        snapshot.total_market_value += after[0] - before[0]
        snapshot.remaining_cost += after[1] - before[1]
        snapshot.holding_gain += after[2] - before[2]
        snapshot.missing_price += after[3] - before[3]
        snapshot.missing_fx += after[4] - before[4]
        if mark["price_days"] or mark["needs_fx"]:
            pending.append(mark)
            gaps.add_mark(mark, snapshot.date)
    index_marks(snapshot, ((snapshot.date, mark) for mark in snapshot.valuation_inputs))
    snapshot.valuation_inputs = pending
    snapshot.save(
        update_fields=[
            "total_market_value",
            "remaining_cost",
            "holding_gain",
            "missing_price",
            "missing_fx",
            "valuation_inputs",
            "updated_at",
        ]
    )
    save_gaps(snapshot, DependencyScope.VALUATION, gaps)


def dependent_returns(user_id: int, day: dt.date) -> Iterator[tuple[int, dt.date]]:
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


def refresh_affected(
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
        refresh_return(snap, previous, snap.return_inputs)
        if revalue and not snap.pending_close:
            for key in dependent_returns(user_id, day):
                if key not in affected:
                    affected[key] = False
                    heapq.heappush(pending, key)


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
        if batch.revise_rates or rate.source == FxRate.Source.MANUAL:
            revisions.append(FxChange(rate))
        else:
            for user_id, day, scope in _fx_dependents(rate):
                add(user_id, day, scope)
    refresh_affected(affected, tuple(revisions))
