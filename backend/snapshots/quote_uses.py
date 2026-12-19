"""Index historical valuations separately from quotes still needed for a backfill."""

from bisect import bisect_right
from collections import defaultdict
from collections.abc import Iterable
from datetime import date, timedelta

from django.db.models import Q, QuerySet

from market_data.models import AssetPrice, FxRate
from market_data.services.quotes import QuoteBatch
from portfolio.domain.marks import price_kind
from portfolio.domain.position import PositionRow
from portfolio.domain.valuation import OpeningMark, ValuationMark
from snapshots.models import DailySnapshot, SnapshotQuoteUse

# Hundreds of OR branches can cost more to plan than looking up the quotes.
MAX_RANGE_CLAUSES = 32


type QuoteUse = tuple[date, int, str, str]


def position_uses(
    day: date, rows: list[PositionRow], pending: list[ValuationMark]
) -> set[QuoteUse]:
    """Identify held positions whose complete marks must follow later price revisions."""
    gaps = {(mark["asset"], mark["kind"]) for mark in pending}
    # A price not yet due only counts as a gap while another input is missing.
    # Recheck the whole close when that input arrives, even on a different asset.
    if any(mark.get("awaiting_release") for mark in pending):
        gaps.clear()
    return {
        (day, row.asset_id, price_kind(row.venue), row.currency)
        for row in rows
        if row.shares > 0 and (row.asset_id, price_kind(row.venue)) not in gaps
    }


def mark_uses(marks: Iterable[tuple[date, OpeningMark]]) -> set[QuoteUse]:
    """Include the whole day if another observation is still awaiting disclosure."""
    entries = list(marks)
    delayed = {day for day, mark in entries if mark.get("awaiting_release")}
    return {
        (day, mark["asset"], mark["kind"], mark["currency"])
        for day, mark in entries
        if day in delayed or (not mark["price_days"] and not mark["needs_fx"])
    }


def index_positions(
    snap: DailySnapshot, rows: list[PositionRow], pending: list[ValuationMark], *, created: bool
) -> None:
    """Replace all references for an individual close."""
    if not created:
        snap.quote_uses.all().delete()
    _insert_uses(snap, position_uses(snap.date, rows, pending))


def index_marks(snap: DailySnapshot, marks: Iterable[tuple[date, OpeningMark]]) -> None:
    """An opening and the position held at close can use the same observation."""
    _insert_uses(snap, mark_uses(marks), ignore_conflicts=True)


def _insert_uses(
    snap: DailySnapshot, uses: set[QuoteUse], *, ignore_conflicts: bool = False
) -> None:
    SnapshotQuoteUse.objects.bulk_create(
        [
            SnapshotQuoteUse(
                snapshot=snap, asset_id=asset_id, kind=kind, currency=currency, date=day
            )
            for day, asset_id, kind, currency in uses
        ],
        ignore_conflicts=ignore_conflicts,
    )


def _quote_intervals(
    series: QuerySet[AssetPrice] | QuerySet[FxRate], changed: set[date]
) -> list[tuple[date, date | None]]:
    """Merge changed observations until an unchanged price or rate takes over."""
    intervals: list[tuple[date, date | None]] = []
    start, last = min(changed), max(changed)
    dates = series.order_by("date").values_list("date", flat=True)
    if (last - start).days + 1 > len(changed):
        # Inspect the shared series once, independently of the number of books.
        # Weekends and holidays without a new observation do not split an interval.
        revisions = sorted(changed)
        for day in dates.filter(date__gt=start, date__lt=last):
            if day < start or day in changed:
                continue
            intervals.append((start, day))
            # day < last guarantees a later revision. Skip the unchanged run.
            start = revisions[bisect_right(revisions, day)]
    intervals.append((start, dates.filter(date__gt=last).first()))
    return intervals


def _covered(
    uses: QuerySet[SnapshotQuoteUse],
    series: QuerySet[AssetPrice] | QuerySet[FxRate],
    changed: set[date],
) -> QuerySet[SnapshotQuoteUse]:
    """Use the price or currency index without an OR branch per short revision."""
    intervals = _quote_intervals(series, changed)
    # Only a bounded number of disjoint ranges can exceed this share of the
    # affected days. A single long carry stays a range even across years.
    total_days = sum((end - start).days for start, end in intervals if end is not None)
    inline_days = total_days // MAX_RANGE_CLAUSES
    covered = Q()
    days: list[date] = []
    for start, end in intervals:
        if end is None:
            covered |= Q(date__gte=start)
        elif (end - start).days <= inline_days:
            days.extend(start + timedelta(days=i) for i in range((end - start).days))
        else:
            covered |= Q(date__gte=start, date__lt=end)
    if days:
        covered |= Q(date__in=days)
    return uses.filter(covered)


def affected_closes(batch: QuoteBatch) -> dict[int, set[date]]:
    """Identify actual historical holders, including sold positions and intervening openings."""
    prices: dict[tuple[int, str], set[date]] = defaultdict(set)
    rates: dict[str, set[date]] = defaultdict(set)
    for price in batch.prices:
        if price.kind != AssetPrice.Kind.IOPV:
            prices[price.asset_id, price.kind].add(price.date)
    for rate in batch.rates:
        if rate.quote == "CNY" and rate.base != "CNY":
            rates[rate.base].add(rate.date)

    affected: dict[int, set[date]] = defaultdict(set)

    def collect(uses: QuerySet[SnapshotQuoteUse]) -> None:
        for owner, day in uses.values_list("snapshot__user_id", "snapshot__date").iterator():
            affected[owner].add(day)

    for (asset_id, kind), dates in prices.items():
        uses = SnapshotQuoteUse.objects.filter(asset_id=asset_id, kind=kind)
        series = AssetPrice.objects.filter(asset_id=asset_id, kind=kind)
        collect(_covered(uses, series, dates))
    for currency, dates in rates.items():
        uses = SnapshotQuoteUse.objects.filter(currency=currency)
        quotes = FxRate.objects.filter(base=currency, quote="CNY")
        collect(_covered(uses, quotes, dates))
    return affected
