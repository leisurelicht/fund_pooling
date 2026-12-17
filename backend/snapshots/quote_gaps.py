"""Read the historical quote requirements of one book for an on-demand sync."""

import datetime as dt
from collections.abc import Iterator

from django.contrib.auth.models import User
from django.db.models import Q

from portfolio.domain.valuation import OpeningMark
from snapshots.models import DailySnapshot, SnapshotFxDependency, SnapshotPriceDependency

type SnapshotRange = tuple[dt.date, dt.date]


def pending_sources(user_id: int, period: SnapshotRange) -> tuple[bool, bool]:
    """Include both provisional valuations and gaps in the frozen return baseline."""
    snapshots = DailySnapshot.objects.filter(user_id=user_id, date__range=period)
    return (
        SnapshotPriceDependency.objects.filter(snapshot__in=snapshots).exists(),
        SnapshotFxDependency.objects.filter(
            snapshot__in=snapshots, base="USD", quote="CNY"
        ).exists(),
    )


def pending_price_dates(
    user: User, through: dt.date, period: SnapshotRange | None = None
) -> Iterator[tuple[int, str, dt.date]]:
    """Include historical obligations even after a position is closed."""
    pending = SnapshotPriceDependency.objects.filter(snapshot__user=user, date__lte=through)
    if period:
        pending = pending.filter(snapshot__date__range=period)
    yield from pending.order_by().values_list("asset_id", "kind", "date").distinct().iterator()


def pending_fx_dates(
    user: User, through: dt.date, base: str, quote: str, period: SnapshotRange | None = None
) -> set[dt.date]:
    """Return the valuation days whose currency conversion remains incomplete."""
    pending = SnapshotFxDependency.objects.filter(
        snapshot__user=user, base=base, quote=quote, date__lte=through
    )
    if period:
        pending = pending.filter(snapshot__date__range=period)
    return set(pending.order_by().values_list("date", flat=True).distinct())


def pending_price_marks(
    user: User, asset_id: int, kind: str, days: set[dt.date], period: SnapshotRange | None = None
) -> Iterator[tuple[dt.date, OpeningMark]]:
    """Return frozen marks whose alternative quote days intersect the requested gaps."""
    pending = SnapshotPriceDependency.objects.filter(
        snapshot__user=user, asset_id=asset_id, kind=kind, date__in=days
    )
    if period:
        # The first day's baseline references its predecessor's valuation. Its
        # fallback prices are alternatives for one mark, not separate failures.
        previous = DailySnapshot.objects.filter(
            user=user, date__lt=period[0], pending_close=False
        ).order_by("-date")
        pending = pending.filter(
            Q(snapshot__date__range=period) | Q(snapshot_id__in=previous.values("pk")[:1])
        )
    for day, valuation, inputs in DailySnapshot.objects.filter(
        pk__in=pending.values("snapshot_id")
    ).values_list("date", "valuation_inputs", "return_inputs"):
        for mark in valuation:
            yield day, mark
        for target, part in inputs.items():
            for mark in part["openings"]:
                yield dt.date.fromisoformat(target), mark
