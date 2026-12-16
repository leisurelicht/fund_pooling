"""按历史产品公告推导行情披露日期和缺口。"""

from collections import defaultdict
from collections.abc import Iterator
from datetime import date

from market_data.calendar import ONE_DAY, Calendar
from market_data.models import Asset, AssetPrice, AssetRule

MAX_MISSED = 3
type PriceKey = tuple[int, str, date]
type FxKey = tuple[str, str, date]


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
