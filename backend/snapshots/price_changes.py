"""Locate provisional valuations affected by a manual price or rate revision."""

from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date
from functools import cached_property

from django.db.models import Q

from market_data.calendar import Calendar
from market_data.models import AssetPrice, AssetRule, FxRate
from market_data.services.disclosure import MAX_MISSED, disclosure_gaps
from portfolio.domain.valuation import OpeningMark, needs_fx, settlement_cutoff
from snapshots.models import DailySnapshot, SnapshotFxDependency, SnapshotPriceDependency


@dataclass
class PriceChange:
    """A quote can supply valuations up to, but excluding, the next observation.

    Dependency rows index the missing days, not the older quote still in use.
    Match the frozen marks within that interval, including entry-day marks on
    later snapshots. All reads take place under the market-data write lock.
    """

    quote: AssetPrice
    _marks: dict[date, tuple[str | None, list[str], bool]] = field(default_factory=dict, init=False)

    @cached_property
    def _next_date(self) -> date | None:
        return (
            self.quote.asset.prices.filter(kind=self.quote.kind, date__gt=self.quote.date)
            .order_by("date")
            .values_list("date", flat=True)
            .first()
        )

    @cached_property
    def _replacement(self) -> AssetPrice | None:
        return (
            self.quote.asset.prices.filter(kind=self.quote.kind, date__lte=self.quote.date)
            .order_by("-date")
            .first()
        )

    @cached_property
    def _rules(self) -> list[AssetRule]:
        return list(self.quote.asset.rules.all())

    def covers(self, day: date, mark: OpeningMark) -> bool:
        """Keep fully frozen marks intact, even on another holding's provisional day."""
        return (
            (bool(mark["price_days"]) or mark["needs_fx"])
            and mark["asset"] == self.quote.asset_id
            and mark["kind"] == self.quote.kind
            and day >= self.quote.date
            and (self._next_date is None or day < self._next_date)
        )

    def _selection(self, day: date) -> tuple[str | None, list[str], bool]:
        if day not in self._marks:
            kind = self.quote.kind
            calendar = Calendar.at(settlement_cutoff(day), nav_deadline=kind == AssetPrice.Kind.NAV)
            gaps, missed = disclosure_gaps(
                self.quote.asset, kind, day, self._replacement, self._rules, calendar
            )
            price = self._replacement if missed < MAX_MISSED else None
            self._marks[day] = (
                str(price.price) if price else None,
                sorted(str(d) for _, _, d in gaps),
                len(gaps) > missed,
            )
        return self._marks[day]

    def revise(self, day: date, mark: OpeningMark) -> None:
        """Apply the new selection to the original units, costs and currency."""
        if self.covers(day, mark):
            mark["price"], mark["price_days"], awaiting = self._selection(day)
            if awaiting:
                mark["awaiting_release"] = True
            else:
                mark.pop("awaiting_release", None)

    def _changes(self, day: date, mark: OpeningMark) -> bool:
        return self.covers(day, mark) and self._selection(day) != (
            mark["price"],
            mark["price_days"],
            mark.get("awaiting_release", False),
        )

    def collect(self, affected: dict[tuple[int, date], bool]) -> None:
        """Search accounts by indexed missing prices and outstanding exchange rates."""
        quote = self.quote
        if quote.kind == AssetPrice.Kind.IOPV:
            return
        # A Saturday observation can supersede a missing Friday mark. Bound the
        # snapshot, not the earliest outstanding trading day, on the lower side.
        prices = SnapshotPriceDependency.objects.filter(
            asset_id=quote.asset_id, kind=quote.kind, snapshot__date__gte=quote.date
        )
        rates = SnapshotFxDependency.objects.filter(
            base=quote.asset.currency, quote="CNY", date__gte=quote.date
        )
        if self._next_date:
            prices = prices.filter(date__lt=self._next_date)
            rates = rates.filter(date__lt=self._next_date)
        candidates = Q(pk__in=prices.values("snapshot_id")) | Q(pk__in=rates.values("snapshot_id"))
        _collect(candidates, self._changes, affected)


@dataclass
class FxChange:
    """A rate can be provisional even when only the price is missing."""

    quote: FxRate

    @cached_property
    def _next_date(self) -> date | None:
        return (
            FxRate.objects.filter(
                base=self.quote.base, quote=self.quote.quote, date__gt=self.quote.date
            )
            .order_by("date")
            .values_list("date", flat=True)
            .first()
        )

    @cached_property
    def _replacement(self) -> FxRate | None:
        return (
            FxRate.objects.filter(
                base=self.quote.base, quote=self.quote.quote, date__lte=self.quote.date
            )
            .order_by("-date")
            .first()
        )

    def covers(self, day: date, mark: OpeningMark) -> bool:
        """Only provisional positions using this currency and source interval can change."""
        return (
            (bool(mark["price_days"]) or mark["needs_fx"])
            and self.quote.quote == "CNY"
            and mark["currency"] == self.quote.base
            and day >= self.quote.date
            and (self._next_date is None or day < self._next_date)
        )

    def revise(self, day: date, mark: OpeningMark) -> None:
        """Replace the frozen fallback or reopen a hole after deletion."""
        if self.covers(day, mark):
            rate = self._replacement
            mark["rate"] = str(rate.rate) if rate else None
            mark["rate_date"] = str(rate.date) if rate else None
            mark["needs_fx"] = needs_fx(mark["currency"], day, rate.date if rate else None)

    def _changes(self, day: date, mark: OpeningMark) -> bool:
        candidate = mark.copy()
        self.revise(day, candidate)
        return candidate != mark

    def collect(self, affected: dict[tuple[int, date], bool]) -> None:
        """Also check opening-day marks frozen on a later settlement."""
        rates = SnapshotFxDependency.objects.filter(
            base=self.quote.base, quote=self.quote.quote, date__gte=self.quote.date
        )
        if self._next_date:
            rates = rates.filter(date__lt=self._next_date)
        prices = SnapshotPriceDependency.objects.filter(
            asset__currency=self.quote.base, snapshot__date__gte=self.quote.date
        )
        candidates = Q(pk__in=prices.values("snapshot_id")) | Q(pk__in=rates.values("snapshot_id"))
        _collect(candidates, self._changes, affected)


def _collect(
    candidates: Q,
    changes: Callable[[date, OpeningMark], bool],
    affected: dict[tuple[int, date], bool],
) -> None:
    """Revalue closing marks before dependent returns, preserving unrelated snapshots."""
    snapshots = DailySnapshot.objects.filter(candidates).values_list(
        "user_id", "date", "valuation_inputs", "return_inputs"
    )
    for user_id, day, valuation, inputs in snapshots.iterator():
        if any(changes(day, mark) for mark in valuation):
            affected[user_id, day] = True
        elif any(
            changes(date.fromisoformat(target), mark)
            for target, part in inputs.items()
            for mark in part["openings"]
        ):
            affected.setdefault((user_id, day), False)
