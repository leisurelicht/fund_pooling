"""Price selection and outstanding quote keys at a daily valuation cut-off."""

from collections import defaultdict
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from typing import TypedDict
from zoneinfo import ZoneInfo

from portfolio.domain import is_trading_day, nyse_core_close
from portfolio.models import Asset, AssetPrice, AssetRule

SHANGHAI = ZoneInfo("Asia/Shanghai")
NEW_YORK = ZoneInfo("America/New_York")
NAV_DEADLINE = time(23, 50)
MAX_MISSED = 3
ONE_DAY = timedelta(days=1)
type PriceKey = tuple[int, str, date]
type FxKey = tuple[str, str, date]


def settlement_cutoff(day: date) -> datetime:
    """The scheduled Shanghai cutoff of this specific valuation day."""
    return datetime.combine(day, NAV_DEADLINE, tzinfo=SHANGHAI)


def valuation_instant(day: date, as_of: datetime) -> datetime:
    """Use the live clock for its own calendar day and the fixed cutoff for other dates."""
    return as_of if day == as_of.astimezone(SHANGHAI).date() else settlement_cutoff(day)


@dataclass
class QuoteGaps:
    """Missing inputs which could change a valuation when supplied."""

    prices: set[PriceKey] = field(default_factory=set)
    rates: set[FxKey] = field(default_factory=set)

    def include(self, other: "QuoteGaps") -> None:
        """Merge inputs across holdings or intervening opening dates."""
        self.prices.update(other.prices)
        self.rates.update(other.rates)


@dataclass
class Calendar:
    """Apply weekday fallback only for a market whose calendar has expired."""

    expired: bool = False
    closed_through: dict[str, date] = field(default_factory=dict)

    @classmethod
    def at(cls, as_of: datetime | None, *, nav_deadline: bool = False) -> "Calendar":
        """Count only completed sessions, and wait until Shanghai 23:50 for a missing NAV."""
        if as_of is None:
            return cls()
        closed = {}
        shanghai = as_of.astimezone(SHANGHAI)
        new_york = as_of.astimezone(NEW_YORK)
        for market, local, end in (
            ("CN", shanghai, time(15)),
            ("US", new_york, nyse_core_close(new_york.date())),
        ):
            closed[market] = (
                local.date() if end is not None and local.time() >= end else local.date() - ONE_DAY
            )
        if nav_deadline:
            settled = (
                shanghai.date() if shanghai.time() >= NAV_DEADLINE else shanghai.date() - ONE_DAY
            )
            closed = {market: min(day, settled) for market, day in closed.items()}
        closed[AssetRule.Calendar.CN_US] = min(closed["CN"], closed["US"])
        return cls(closed_through=closed)

    def is_open(self, market: str, day: date) -> bool:
        """Resolve an individual market or a joint opening date."""
        if market == AssetRule.Calendar.CN_US:
            return self.is_open("CN", day) and self.is_open("US", day)
        status = is_trading_day(market, day, with_status=True)
        self.expired |= status.expired
        return status.is_open


def disclosure_dates(
    asset: Asset,
    kind: str,
    day: date,
    versions: list[AssetRule],
    calendar: Calendar,
) -> Iterator[tuple[date, bool]]:
    """Yield price days backwards and whether their notice is due at the given day-end."""
    current = day
    # Number of market sessions strictly after the candidate price's date.
    elapsed: dict[str, int] = defaultdict(int)
    calendars = {asset.market}
    for version in versions:
        calendars.add(
            (version.nav_calendar if kind == "nav" else version.close_calendar) or asset.market
        )
    index = 0
    while True:
        while index < len(versions) and versions[index].effective_from > current:
            index += 1
        rule = versions[index] if index < len(versions) else None
        market, lag = asset.market, 0
        if rule:
            if kind == AssetPrice.Kind.NAV:
                market, lag = rule.nav_calendar or market, rule.nav_lag_days or 0
            else:
                market, lag = rule.close_calendar or market, rule.close_lag_days or 0
        opened = {m for m in calendars if calendar.is_open(m, current)}
        completed = {m for m in opened if current <= calendar.closed_through.get(m, date.max)}
        if market in opened:
            # Unfinished sessions are still relevant if a mark arrives later,
            # but do not consume one of the three missed disclosures.
            yield current, market in completed and elapsed[market] >= lag
        for m in completed:
            elapsed[m] += 1
        if current == date.min:
            break
        current -= ONE_DAY


def disclosure_gaps(  # noqa: PLR0913, PLR0917
    asset: Asset,
    kind: str,
    day: date,
    price: AssetPrice | None,
    versions: list[AssetRule],
    calendar: Calendar,
) -> tuple[set[PriceKey], int]:
    """Find the three most recent outstanding disclosures, using each price day's notice.

    The third miss already excludes the old mark. An older backfill cannot affect that
    day's value until at least one of these three newer prices becomes available.
    """
    # Liquidated funds have no further disclosure obligations. The caller already
    # selected the latest quote of the correct kind on or before the valuation day.
    if asset.status == Asset.Status.LIQUIDATED and price is not None:
        return set(), 0
    gaps: set[PriceKey] = set()
    awaiting_release: set[PriceKey] = set()
    for current, due in disclosure_dates(asset, kind, day, versions, calendar):
        if price is not None and current <= price.date:
            break
        (gaps if due else awaiting_release).add((asset.pk, kind, current))
        if len(gaps) >= MAX_MISSED:
            break
    return gaps | awaiting_release, len(gaps)


class OpeningMark(TypedDict):
    """Frozen inputs to one imported position's entry-day valuation."""

    asset: int
    kind: str
    shares: str
    price: str | None
    currency: str
    rate: str | None
    price_days: list[str]
    needs_fx: bool
    rate_date: str | None


def opening_value(mark: OpeningMark) -> Decimal | None:
    """Mark imported units in CNY, retaining the original per-pool cent rounding."""
    if mark["price"] is None or mark["rate"] is None:
        return None
    return (Decimal(mark["shares"]) * Decimal(mark["price"]) * Decimal(mark["rate"])).quantize(
        Decimal("0.01")
    )


class ValuationMark(OpeningMark):
    """One aggregated asset/venue whose subsequent quote can change the snapshot."""

    cost: str
