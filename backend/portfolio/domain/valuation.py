"""Price selection and outstanding quote keys at a daily valuation cut-off."""

from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import Decimal
from typing import TypedDict

from portfolio.domain import SATURDAY, CalendarExpiredError, is_trading_day
from portfolio.models import Asset, AssetPrice, AssetRule

MAX_MISSED = 3
ONE_DAY = timedelta(days=1)
type PriceKey = tuple[int, str, date]
type FxKey = tuple[str, str, date]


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

    def is_open(self, market: str, day: date) -> bool:
        """Resolve an individual market or a joint opening date."""
        if market == AssetRule.Calendar.CN_US:
            return self.is_open("CN", day) and self.is_open("US", day)
        try:
            return is_trading_day(market, day)
        except CalendarExpiredError:
            self.expired = True
            return day.weekday() < SATURDAY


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
    gaps: set[PriceKey] = set()
    awaiting_release: set[PriceKey] = set()
    current = day
    # Number of market sessions strictly after the candidate price's date.
    elapsed: dict[str, int] = defaultdict(int)
    calendars = {asset.market}
    for version in versions:
        calendars.add(
            (version.nav_calendar if kind == "nav" else version.close_calendar) or asset.market
        )
    index = 0
    while (price is None or current > price.date) and len(gaps) < MAX_MISSED:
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
        if market in opened:
            target = gaps if elapsed[market] >= lag else awaiting_release
            target.add((asset.pk, kind, current))
        for m in opened:
            elapsed[m] += 1
        if current == date.min:
            break
        current -= ONE_DAY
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
