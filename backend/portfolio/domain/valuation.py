"""个人估值时点、缺少的行情以及已冻结的快照输入。"""

from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal
from typing import NotRequired, TypedDict

from market_data.calendar import NAV_DEADLINE, SHANGHAI, ecb_reference_day
from market_data.services.disclosure import FxKey, PriceKey


def settlement_cutoff(day: date) -> datetime:
    """The scheduled Shanghai cutoff of this specific valuation day."""
    return datetime.combine(day, NAV_DEADLINE, tzinfo=SHANGHAI)


def valuation_instant(day: date, as_of: datetime) -> datetime:
    """Use the live clock for its own calendar day and the fixed cutoff for other dates."""
    return as_of if day == as_of.astimezone(SHANGHAI).date() else settlement_cutoff(day)


def needs_fx(currency: str, day: date, quoted_on: date | None) -> bool:
    """An older rate can value the position while its latest reference is still missing."""
    if currency == "CNY":
        return False
    required = ecb_reference_day(day) if currency == "USD" else day
    return quoted_on is None or quoted_on < required


@dataclass
class QuoteGaps:
    """Missing inputs which could change a valuation when supplied."""

    prices: set[PriceKey] = field(default_factory=set)
    rates: set[FxKey] = field(default_factory=set)

    def add_mark(self, mark: "OpeningMark", day: date) -> None:
        """持仓估值、日结及报价回补按相同键记录依赖。"""
        self.prices.update(
            (mark["asset"], mark["kind"], date.fromisoformat(d)) for d in mark["price_days"]
        )
        if mark["needs_fx"]:
            self.rates.add((mark["currency"], "CNY", day))

    def include(self, other: "QuoteGaps") -> None:
        """Merge inputs across holdings or intervening opening dates."""
        self.prices.update(other.prices)
        self.rates.update(other.rates)


class OpeningMark(TypedDict):
    """Frozen inputs to one imported position's entry-day valuation."""

    asset: int
    kind: str
    shares: str
    price: str | None
    currency: str
    rate: str | None
    price_days: list[str]
    # Some candidate prices are still within the product's disclosure window.
    awaiting_release: NotRequired[bool]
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
