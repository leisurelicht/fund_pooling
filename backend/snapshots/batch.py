"""Collect a locked replay in memory and persist only changed closes and references."""

from dataclasses import dataclass
from datetime import date
from itertools import batched

from django.contrib.auth.models import User

from portfolio.domain.position import PositionRow
from portfolio.domain.valuation import QuoteGaps
from snapshots.models import (
    DailySnapshot,
    DependencyScope,
    SnapshotFxDependency,
    SnapshotPriceDependency,
    SnapshotQuoteUse,
)
from snapshots.quote_uses import QuoteUse, mark_uses, position_uses
from snapshots.returns import DayInputs, calculate_return, previous_gaps

LINK_BATCH_SIZE = 1000

# User and date identify the row. Preserve its original creation time and primary key.
VALUE_FIELDS = [
    "pending_close",
    "baseline_only",
    "total_market_value",
    "remaining_cost",
    "holding_gain",
    "realized_gain",
    "in_transit",
    "net_inflow",
    "missing_price",
    "missing_fx",
    "valuation_inputs",
    "daily_gain",
    "daily_gain_pct",
    "daily_gain_reason",
    "return_inputs",
]


@dataclass
class Close:
    """All dependency sets for one close, including its predecessor's valuation gaps."""

    snapshot: DailySnapshot
    uses: set[QuoteUse]
    valuation: QuoteGaps
    baseline: QuoteGaps


def _sync_links[T: (SnapshotQuoteUse, SnapshotPriceDependency, SnapshotFxDependency)](
    model: type[T],
    fields: tuple[str, ...],
    existing: list[int],
    desired: set[tuple[object, ...]],
) -> None:
    """Match on snapshot and business fields, retaining identical rows and their keys."""
    obsolete = []
    names = ("snapshot_id", *fields)
    stored = model.objects.filter(snapshot_id__in=existing).values_list("pk", *names)
    for pk, *values in stored.iterator():
        key = tuple(values)
        if key in desired:
            desired.remove(key)
        else:
            obsolete.append(pk)
    for ids in batched(obsolete, LINK_BATCH_SIZE, strict=False):
        model.objects.filter(pk__in=ids).delete()
    for keys in batched(desired, LINK_BATCH_SIZE, strict=False):
        model.objects.bulk_create([model(**dict(zip(names, key, strict=True))) for key in keys])


class SnapshotBatch:
    """Stage complete closes in date order inside the existing book and market locks."""

    def __init__(self, user: User, days: list[date], previous: DailySnapshot | None) -> None:
        """Lock target rows once and read the initial baseline outside the interval."""
        self.stored = {
            snap.date: snap
            for snap in DailySnapshot.objects.select_for_update()
            .filter(user=user, date__in=days)
            .order_by("date")
        }
        self.previous = previous
        self.prior_gaps = previous_gaps(previous)
        self.closes: list[Close] = []

    def add(
        self,
        snap: DailySnapshot,
        inputs: dict[str, DayInputs],
        rows: list[PositionRow],
        valuation: QuoteGaps,
        *,
        reprice_only: bool,
    ) -> bool:
        """Carry only valuation gaps forward. Baseline gaps never propagate a second time."""
        old = self.stored.get(snap.date)
        if old and reprice_only:
            snap.baseline_only = old.baseline_only
        baseline = calculate_return(snap, self.previous, inputs, fresh=True)
        baseline.include(self.prior_gaps)
        self.previous = snap
        self.prior_gaps = valuation
        uses = position_uses(snap.date, rows, snap.valuation_inputs)
        uses.update(
            mark_uses(
                (date.fromisoformat(day), mark)
                for day, part in inputs.items()
                for mark in part["openings"]
            )
        )
        self.closes.append(Close(snap, uses, valuation, baseline))
        return old is None

    def flush(self) -> None:
        """Persist parent rows first so new foreign keys use PostgreSQL's returned IDs."""
        changed = []
        for close in self.closes:
            snap = close.snapshot
            old = self.stored.get(snap.date)
            if old:
                snap.pk = old.pk
                if all(getattr(snap, name) == getattr(old, name) for name in VALUE_FIELDS):
                    continue
            changed.append(snap)
        if changed:
            DailySnapshot.objects.bulk_create(
                changed,
                update_conflicts=True,
                unique_fields=["user", "date"],
                update_fields=[*VALUE_FIELDS, "updated_at"],
            )
        existing = [snap.pk for snap in self.stored.values()]
        _sync_links(
            SnapshotQuoteUse,
            ("date", "asset_id", "kind", "currency"),
            existing,
            {(c.snapshot.pk, *key) for c in self.closes for key in c.uses},
        )
        prices: set[tuple[object, ...]] = set()
        rates: set[tuple[object, ...]] = set()
        for close in self.closes:
            for scope, gaps in (
                (DependencyScope.VALUATION, close.valuation),
                (DependencyScope.BASELINE, close.baseline),
            ):
                prices.update((close.snapshot.pk, scope, *key) for key in gaps.prices)
                rates.update((close.snapshot.pk, scope, *key) for key in gaps.rates)
        _sync_links(
            SnapshotPriceDependency, ("scope", "asset_id", "kind", "date"), existing, prices
        )
        _sync_links(SnapshotFxDependency, ("scope", "base", "quote", "date"), existing, rates)
