"""按持有区间、披露日历与历史快照缺口选择并补齐基金价格。"""

from collections import defaultdict
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal

from django.contrib.auth.models import User
from django.db import DatabaseError

from market_data.calendar import SHANGHAI, Calendar
from market_data.models import Asset, AssetPrice, AssetRule
from market_data.providers import sources
from market_data.services.disclosure import MAX_MISSED, disclosure_dates, disclosure_gaps
from market_data.services.quotes import store_quotes
from portfolio.domain.exposure import HoldingIntervals
from portfolio.domain.valuation import valuation_instant
from quote_sync.results import Batch, Failure, failure
from snapshots.quote_gaps import SnapshotRange, pending_price_dates, pending_price_marks


@dataclass
class ExposureDates:
    """Separate price days actually held from earlier prices usable at an opening."""

    held: set[date] = field(default_factory=set)
    openings: dict[date, date] = field(default_factory=dict)
    gaps: set[date] = field(default_factory=set)

    def all(self) -> set[date]:
        """All potential observations when asking the source."""
        return self.held | self.gaps | set(self.openings.values())


def _dates_for_exposure(
    periods: list[tuple[date, date]], gaps: set[date], disclosures: Iterator[tuple[date, bool]]
) -> ExposureDates:
    first = min(gaps | {start for start, _ in periods})
    dates = ExposureDates()
    index = len(periods) - 1
    for price_day, due in disclosures:
        if due:
            if price_day in gaps:
                dates.gaps.add(price_day)
            while index >= 0 and price_day <= periods[index][0]:
                start = periods[index][0]
                if price_day == start:
                    dates.held.add(price_day)
                else:
                    dates.openings[start] = price_day
                index -= 1
            if index >= 0 and price_day <= periods[index][1]:
                dates.held.add(price_day)
        if price_day <= first and index < 0:
            break
    return dates


@dataclass
class PriceTarget:
    """One requested series and the held-day or historical obligations in that request."""

    asset: Asset
    kind: str
    days: set[date]
    required: set[date]
    held_required: set[date]


def _stored_opening_price(asset: Asset, kind: str, start: date) -> AssetPrice | None:
    return (
        AssetPrice.objects.filter(asset=asset, kind=kind, date__lte=start).order_by("-date").first()
    )


def _has_usable_price(
    asset: Asset, kind: str, day: date, versions: list[AssetRule], calendar: Calendar
) -> bool:
    price = _stored_opening_price(asset, kind, day)
    if price is None:
        return False
    _, missed = disclosure_gaps(asset, kind, day, price, versions, calendar)
    return missed < MAX_MISSED


def _price_target(
    asset: Asset, kind: str, as_of: datetime, periods: list[tuple[date, date]], gaps: set[date]
) -> PriceTarget:
    day = as_of.astimezone(SHANGHAI).date()
    versions = list(asset.rules.all())

    def needed(calendar: Calendar) -> ExposureDates:
        return _dates_for_exposure(
            periods,
            gaps,
            disclosure_dates(asset, kind, day, versions, calendar),
        )

    closed = Calendar.at(as_of)
    eligible = needed(closed)
    deadline = Calendar.at(as_of, nav_deadline=kind == AssetPrice.Kind.NAV)
    due = eligible if closed.closed_through == deadline.closed_through else needed(deadline)
    held_required = due.held.copy()
    for start, previous in due.openings.items():
        # Until a price from the held range is due, a usable prior observation
        # covers the opening. With none, report the newest already-due date even
        # if the market has closed and a newer NAV could arrive this evening.
        opening_clock = Calendar.at(
            valuation_instant(start, as_of), nav_deadline=kind == AssetPrice.Kind.NAV
        )
        if not _has_usable_price(asset, kind, start, versions, opening_clock) or (
            start != day
            and start == periods[-1][0]
            and not _has_usable_price(asset, kind, day, versions, deadline)
        ):
            held_required.add(previous)
    required = held_required | due.gaps
    dates = eligible.all() | required
    if dates:
        dates.difference_update(
            AssetPrice.objects.filter(
                asset=asset, kind=kind, date__range=(min(dates), max(dates))
            ).values_list("date", flat=True)
        )
    return PriceTarget(asset, kind, dates, required & dates, held_required & dates)


def _opening_fallbacks(
    target: PriceTarget,
    as_of: datetime,
    periods: list[tuple[date, date]],
    primary: dict[date, Decimal],
) -> dict[date, Decimal]:
    """Use only a newer, still usable fallback if the primary source missed an opening."""
    asset, kind = target.asset, target.kind
    versions = list(asset.rules.all())
    groups = []
    for start, _ in periods:
        deadline = Calendar.at(
            valuation_instant(start, as_of), nav_deadline=kind == AssetPrice.Kind.NAV
        )
        stored = _stored_opening_price(asset, kind, start)
        received = max((d for d in primary if d <= start), default=None)
        if received and (stored is None or received > stored.date):
            stored = AssetPrice(asset=asset, kind=kind, date=received, price=primary[received])
        candidates, _ = disclosure_gaps(asset, kind, start, stored, versions, deadline)
        earlier = {d for _, _, d in candidates if d < start} - target.days
        if earlier:
            groups.append(earlier)
    if not groups:
        return {}
    # Historical candidates use their own valuation day's miss budget. A recent
    # opening must additionally respect the current disclosure lag and market close.
    candidates_by_day = set.union(*groups)
    requested = _dates_for_exposure(
        [],
        candidates_by_day,
        disclosure_dates(
            asset, kind, as_of.astimezone(SHANGHAI).date(), versions, Calendar.at(as_of)
        ),
    ).gaps
    if not requested:
        return {}
    try:
        fallback = sources.fund_prices(asset, kind, requested)
    except sources.QuoteSourceError:
        return {}
    selected = [max(matches) for group in groups if (matches := group & fallback.keys())]
    return {day: fallback[day] for day in selected}


def _sync_price_kind(
    target: PriceTarget, as_of: datetime, periods: list[tuple[date, date]]
) -> tuple[int, list[Failure]]:
    asset, kind = target.asset, target.kind
    try:
        marks = sources.fund_prices(asset, kind, target.days)
        if periods and target.days - marks.keys():
            marks.update(_opening_fallbacks(target, as_of, periods, marks))
        provider = sources.NAV_PROVIDER if kind == AssetPrice.Kind.NAV else sources.CLOSE_PROVIDER
        changed = store_quotes(
            prices=[
                AssetPrice(asset=asset, kind=kind, date=day, price=price, provider=provider)
                for day, price in marks.items()
            ]
        )
    except (sources.QuoteSourceError, DatabaseError) as exc:
        reason = str(exc) if isinstance(exc, sources.QuoteSourceError) else "行情存储失败"
        return 0, [failure(asset.code, kind, day, reason) for day in sorted(target.required)]
    return changed, [
        failure(asset.code, kind, day, "行情源缺少到期价格")
        for day in sorted(target.required - marks.keys())
    ]


def _price_targets(
    user: User,
    as_of: datetime,
    held: HoldingIntervals,
    period: SnapshotRange | None = None,
    *,
    series: set[tuple[str, str]] | None = None,
) -> Iterator[PriceTarget]:
    gaps: dict[int, dict[str, set[date]]] = defaultdict(lambda: defaultdict(set))
    for asset_id, kind, day in pending_price_dates(user, as_of.astimezone(SHANGHAI).date(), period):
        gaps[asset_id][kind].add(day)
    assets = (
        Asset.objects.filter(pk__in=held.keys() | gaps.keys())
        .exclude(status=Asset.Status.LIQUIDATED)
        .prefetch_related("rules")
    )
    if series is not None:
        # The locked recheck need not replay the calendars of successful funds.
        assets = assets.filter(code__in={code for code, _ in series})
    for asset in assets:
        kinds = set(gaps[asset.pk])
        if asset.pk in held:
            kinds.add(AssetPrice.Kind.NAV)
            if asset.is_listed:
                kinds.add(AssetPrice.Kind.CLOSE)
        for kind in sorted(kinds):
            if series is not None and (asset.code, kind) not in series:
                continue
            target = _price_target(asset, kind, as_of, held.get(asset.pk, []), gaps[asset.pk][kind])
            if target.days:
                yield target


def sync_prices(
    user: User, as_of: datetime, held: HoldingIntervals, period: SnapshotRange | None = None
) -> Batch:
    """按共享资产和价格种类分别请求，单个来源失败时继续同步其他行情。"""
    batch = Batch()
    for target in _price_targets(user, as_of, held, period):
        batch.request(target.asset.code, target.kind, target.days)
        changed, missing = _sync_price_kind(target, as_of, held.get(target.asset.pk, []))
        batch.finish(target.asset.code, changed, missing)
    return batch


def _outstanding_price_days(
    user: User, target: PriceTarget, as_of: datetime, period: SnapshotRange | None = None
) -> set[date]:
    """Report held-day obligations and the newest due mark for each independent valuation."""
    asset, kind = target.asset, target.kind
    required = target.held_required.copy()
    extra = target.required - required
    if not extra:
        return required
    # Snapshot indexes contain up to three alternatives for the same frozen
    # valuation. Keep fetching all of them, but only its newest applicable price
    # is an independent failure. Other valuations may require different dates.
    covered = set()
    versions = list(asset.rules.all())
    for day, mark in pending_price_marks(user, asset.pk, kind, extra, period):
        if (mark["asset"], mark["kind"]) != (asset.pk, kind):
            continue
        candidates = {date.fromisoformat(d) for d in mark["price_days"]}
        missing = candidates & target.required
        if missing:
            covered.update(missing)
            # A frozen valuation without a usable mark needs the latest already-due
            # option. A valuation covered by an earlier mark can wait for its own
            # disclosure, including while today's market is still open.
            desired = max(candidates)
            deadline = Calendar.at(
                valuation_instant(day, as_of), nav_deadline=kind == AssetPrice.Kind.NAV
            )
            if (
                desired not in missing
                and mark["price"] is None
                and not _has_usable_price(asset, kind, day, versions, deadline)
            ):
                desired = max(missing)
            required.add(desired)
    # Preserve explicit historical dependencies that have no frozen mark attached.
    return (required & target.required) | (extra - covered)


def outstanding_price_failures(
    user: User,
    as_of: datetime,
    held: HoldingIntervals,
    failures: list[Failure],
    period: SnapshotRange | None = None,
) -> list[Failure]:
    """After snapshot repair, retain only prices still needed for an actual valuation."""
    series = {(f["code"], f["kind"]) for f in failures}
    needed = {
        (target.asset.code, target.kind, day.isoformat())
        for target in _price_targets(user, as_of, held, period, series=series)
        for day in _outstanding_price_days(user, target, as_of, period)
    }
    return [f for f in failures if (f["code"], f["kind"], f["date"]) in needed]
