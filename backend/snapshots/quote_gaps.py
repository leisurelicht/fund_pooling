"""Read the historical quote requirements of one book for an on-demand sync."""

import datetime as dt
from collections.abc import Iterator

from django.contrib.auth.models import User

from portfolio.domain.valuation import OpeningMark
from snapshots.models import DailySnapshot, SnapshotFxDependency, SnapshotPriceDependency


def pending_price_dates(user: User, through: dt.date) -> Iterator[tuple[int, str, dt.date]]:
    """Include historical obligations even after a position is closed."""
    yield from (
        SnapshotPriceDependency.objects.filter(snapshot__user=user, date__lte=through)
        .order_by()
        .values_list("asset_id", "kind", "date")
        .distinct()
        .iterator()
    )


def pending_fx_dates(user: User, through: dt.date, base: str, quote: str) -> set[dt.date]:
    """Return the valuation days whose currency conversion remains incomplete."""
    return set(
        SnapshotFxDependency.objects.filter(
            snapshot__user=user, base=base, quote=quote, date__lte=through
        )
        .order_by()
        .values_list("date", flat=True)
        .distinct()
    )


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
