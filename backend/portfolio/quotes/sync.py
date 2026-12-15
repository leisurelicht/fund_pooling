"""Select due disclosures for one ledger and feed public prices into snapshot backfill."""

from collections import defaultdict
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal
from itertools import chain
from typing import TypedDict

from django.contrib.auth.models import User
from django.db import DatabaseError
from django.db.models import Exists, OuterRef
from django.utils import timezone

from portfolio.domain.ledger import ZERO, load_ledger
from portfolio.domain.snapshots import (
    HistoricalGaps,
    pending_price_marks,
    prepare_quote_gaps,
    store_quotes,
)
from portfolio.domain.valuation import (
    MAX_MISSED,
    ONE_DAY,
    Calendar,
    QuoteGaps,
    disclosure_dates,
    disclosure_gaps,
    valuation_instant,
)
from portfolio.models import (
    Asset,
    AssetPrice,
    AssetRule,
    FxRate,
    SIPPlan,
    SnapshotFxDependency,
    SnapshotPriceDependency,
    Transaction,
    UserSettings,
)
from portfolio.models.sip import SIPMissingRate
from portfolio.quotes import sources

type HoldingIntervals = dict[int, list[tuple[date, date]]]


class Failure(TypedDict):
    """The exact missing price or currency pair, suitable for the settings failure list."""

    code: str
    kind: str
    date: str
    reason: str


@dataclass
class Batch:
    """Count a fund/pair once; a partial history can have writes and outstanding failures."""

    updated: set[str] = field(default_factory=set)
    failures: list[Failure] = field(default_factory=list)

    def finish(self, code: str, changed: int, failures: list[Failure]) -> None:
        """A no-op advances neither the counts nor the source's last-success timestamp."""
        if changed:
            self.updated.add(code)
        self.failures.extend(failures)

    def counts(self) -> dict[str, int]:
        """Count distinct assets/pairs after all obsolete failure dates have been removed."""
        failed = {f["code"] for f in self.failures}
        return {"success": len(self.updated - failed), "failed": len(failed)}


def _failure(code: str, kind: str, day: date, reason: str) -> Failure:
    return Failure(code=code, kind=kind, date=day.isoformat(), reason=reason)


def _holding_intervals(user: User, day: date) -> HoldingIntervals:
    """Recover the actual periods of exposure for assets that are still held today."""
    changes: dict[int, dict[date, Decimal]] = defaultdict(lambda: defaultdict(Decimal))
    for event in load_ledger(user, day).settlements:
        changes[event.order.asset_id][event.day] += event.share_change
    result = {}
    for key, daily in changes.items():
        units = ZERO
        start = None
        periods = []
        for effective, change in daily.items():  # load_ledger orders settlements by effective day
            units += change
            if units > 0 and start is None:
                start = effective
            elif units <= 0 and start is not None:
                periods.append((start, effective - ONE_DAY))
                start = None
        if start is not None:
            result[key] = [*periods, (start, day)]
    return result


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
    day = as_of.astimezone(sources.SHANGHAI).date()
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
            asset, kind, as_of.astimezone(sources.SHANGHAI).date(), versions, Calendar.at(as_of)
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
        return 0, [_failure(asset.code, kind, day, reason) for day in sorted(target.required)]
    return changed, [
        _failure(asset.code, kind, day, "行情源缺少到期价格")
        for day in sorted(target.required - marks.keys())
    ]


def _price_targets(
    user: User, as_of: datetime, held: HoldingIntervals, legacy: QuoteGaps
) -> Iterator[PriceTarget]:
    gaps: dict[int, dict[str, set[date]]] = defaultdict(lambda: defaultdict(set))
    for asset_id, kind, day in legacy.prices:
        gaps[asset_id][kind].add(day)
    for asset_id, kind, day in (
        SnapshotPriceDependency.objects.filter(
            snapshot__user=user,
            date__lte=timezone.localdate(as_of),
        )
        .order_by()
        .values_list("asset_id", "kind", "date")
        .distinct()
    ):
        gaps[asset_id][kind].add(day)
    assets = (
        Asset.objects.filter(pk__in=held.keys() | gaps.keys())
        .exclude(status=Asset.Status.LIQUIDATED)
        .prefetch_related("rules")
    )
    for asset in assets:
        kinds = set(gaps[asset.pk])
        if asset.pk in held:
            kinds.add(AssetPrice.Kind.NAV)
            if asset.is_listed:
                kinds.add(AssetPrice.Kind.CLOSE)
        for kind in sorted(kinds):
            target = _price_target(asset, kind, as_of, held.get(asset.pk, []), gaps[asset.pk][kind])
            if target.days:
                yield target


def _sync_prices(user: User, as_of: datetime, held: HoldingIntervals, legacy: QuoteGaps) -> Batch:
    batch = Batch()
    for target in _price_targets(user, as_of, held, legacy):
        changed, missing = _sync_price_kind(target, as_of, held.get(target.asset.pk, []))
        batch.finish(target.asset.code, changed, missing)
    return batch


def _outstanding_price_days(
    user: User, target: PriceTarget, legacy: HistoricalGaps, as_of: datetime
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
    for day, mark in chain(legacy.marks, pending_price_marks(user, asset.pk, kind, extra)):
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


def _sip_fx_days(user: User, today: date, latest: date) -> set[date]:
    """Prepare the next USD debit and earlier executions still blocked by a missing rate."""
    plans = SIPPlan.objects.filter(
        user=user, channel__user=user, asset__currency=Asset.Currency.USD
    )
    # A first debit needs a quote before it can create any holdings. The next
    # scheduled run is in the morning, before the new ECB release.
    active = plans.filter(status=SIPPlan.Status.ACTIVE, asset__status=Asset.Status.NORMAL).exclude(
        end_type=SIPPlan.EndType.BY_DATE, end_date__lt=today
    )
    days = {latest} if active.exists() else set()
    booked = Transaction.objects.filter(
        user=user, sip_plan_id=OuterRef("plan_id"), trade_date=OuterRef("execution")
    )
    missed = SIPMissingRate.objects.filter(plan__in=plans, execution__lte=today).exclude(
        Exists(booked)
    )
    for execution in missed.order_by().values_list("execution", flat=True).distinct():
        days.add(min(sources.ecb_reference_day(execution), latest))
    return days


def _fx_days(
    user: User, held: HoldingIntervals, as_of: datetime, legacy: QuoteGaps, *, manual: bool
) -> set[date]:
    latest = sources.latest_ecb_day(as_of)
    days = _sip_fx_days(user, timezone.localdate(as_of), latest)
    if manual:
        days.add(latest)
    for pk in Asset.objects.filter(pk__in=held, currency="USD").values_list("pk", flat=True):
        for start, end in held[pk]:
            first = sources.ecb_reference_day(start)
            day = min(sources.ecb_reference_day(end), latest)
            while day >= first:
                days.add(day)
                day = sources.ecb_reference_day(day - ONE_DAY)
    for base, quote, target in legacy.rates:
        if (base, quote) == ("USD", "CNY"):
            days.add(min(sources.ecb_reference_day(target), latest))
    for target in (
        SnapshotFxDependency.objects.filter(
            snapshot__user=user, base="USD", quote="CNY", date__lte=timezone.localdate(as_of)
        )
        .order_by()
        .values_list("date", flat=True)
        .distinct()
    ):
        days.add(min(sources.ecb_reference_day(target), latest))
    if days:
        days.difference_update(
            FxRate.objects.filter(
                base="USD", quote="CNY", date__range=(min(days), max(days))
            ).values_list("date", flat=True)
        )
    return days


def _sync_fx(days: set[date]) -> Batch:
    batch = Batch()
    if not days:
        return batch
    try:
        marks = sources.usd_cny_rates(days)
        written = store_quotes(
            rates=[
                FxRate(base="USD", quote="CNY", date=day, rate=rate, provider=sources.FX_PROVIDER)
                for day, rate in marks.items()
            ]
        )
        missing = [
            _failure("USD/CNY", "fx", day, "欧洲央行缺少同日双边报价")
            for day in sorted(days - marks.keys())
        ]
        batch.finish("USD/CNY", written, missing)
    except (sources.QuoteSourceError, DatabaseError) as exc:
        reason = str(exc) if isinstance(exc, sources.QuoteSourceError) else "汇率存储失败"
        batch.finish("USD/CNY", 0, [_failure("USD/CNY", "fx", d, reason) for d in sorted(days)])
    return batch


def sync_quotes(
    user: User, *, as_of: datetime | None = None, manual: bool = True
) -> dict[str, object]:
    """Sync enabled sources, including FX for foreign positions and scheduled debits."""
    as_of = as_of or timezone.now()
    settings, _ = UserSettings.objects.get_or_create(user=user)
    day = timezone.localdate(as_of)
    enabled = settings.price_sync_enabled or settings.fx_sync_enabled
    held = _holding_intervals(user, day) if enabled else {}
    legacy = prepare_quote_gaps(user, day) if enabled else QuoteGaps()
    price = _sync_prices(user, as_of, held, legacy) if settings.price_sync_enabled else Batch()
    fx = (
        _sync_fx(_fx_days(user, held, as_of, legacy, manual=manual))
        if settings.fx_sync_enabled
        else Batch()
    )
    # A newly stored mark may retire older alternative dates or restore another
    # source's baseline. Keep only omissions that still affect a held range or snapshot.
    if price.failures or fx.failures:
        remaining = prepare_quote_gaps(user, day)
        if price.failures:
            needed_prices = {
                (target.asset.code, target.kind, d.isoformat())
                for target in _price_targets(user, as_of, held, remaining)
                for d in _outstanding_price_days(user, target, remaining, as_of)
            }
            price.failures = [
                f for f in price.failures if (f["code"], f["kind"], f["date"]) in needed_prices
            ]
        if fx.failures:
            needed_fx = {
                d.isoformat() for d in _fx_days(user, held, as_of, remaining, manual=manual)
            }
            fx.failures = [f for f in fx.failures if f["date"] in needed_fx]
    finished = timezone.now()
    fields: dict[str, object] = {
        "last_sync_failures": price.failures + fx.failures,
        "updated_at": finished,
    }
    if price.updated:
        fields["price_synced_at"] = finished
    if fx.updated:
        fields["fx_synced_at"] = finished
    # The owner may have cleared the book during a network request. Never recreate
    # those settings or attach an old job's result to the new settings row.
    UserSettings.objects.filter(pk=settings.pk).update(**fields)
    return {
        "price": {**price.counts(), "failures": price.failures},
        "fx": fx.counts(),
        "as_of": timezone.localtime(as_of).isoformat(),
    }
