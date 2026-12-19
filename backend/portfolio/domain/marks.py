"""按持仓场所选择行情，保留估值和历史回补所需的价格及汇率依据。"""

from collections import defaultdict
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal

from market_data.calendar import Calendar
from market_data.models import AssetPrice
from market_data.services.disclosure import MAX_MISSED, disclosure_gaps
from portfolio.domain.market_history import MarketHistory, MarkKey, latest, load_market_history
from portfolio.domain.valuation import OpeningMark, needs_fx
from transactions.domain.balances import Balance
from transactions.domain.ledger import Ledger
from transactions.models import Transaction


def price_kind(venue: str) -> AssetPrice.Kind:
    """场内用收盘价，场外用单位净值。"""
    return AssetPrice.Kind.CLOSE if venue == Transaction.Venue.EXCHANGE else AssetPrice.Kind.NAV


@dataclass
class MarketMarks:
    """同一估值时点的可用报价，以及会因补价而变化的资产。"""

    marks: dict[MarkKey, OpeningMark]
    provisional: set[MarkKey]
    prices: dict[MarkKey, AssetPrice]
    rates: dict[str, Decimal]
    calendar_expired: bool


def load_marks(
    balances: list[Balance], day: date, *, as_of: datetime, history: MarketHistory | None = None
) -> MarketMarks:
    """逐日独立判断披露和过期，避免修改复用的原始报价。"""
    if history is None:
        history = load_market_history({b.asset.pk: b.asset for b in balances}, day, day)
    prices = {key: p for key, series in history.prices.items() if (p := latest(series, day))}
    fx_quotes = {base: r for base, series in history.rates.items() if (r := latest(series, day))}
    rates = {base: quote.rate for base, quote in fx_quotes.items()}
    rates["CNY"] = Decimal(1)
    calendars = {
        AssetPrice.Kind.NAV: Calendar.at(as_of, nav_deadline=True),
        AssetPrice.Kind.CLOSE: Calendar.at(as_of),
    }
    marks: dict[MarkKey, OpeningMark] = {}
    provisional: set[MarkKey] = set()
    for balance in balances:
        kind = price_kind(balance.venue)
        asset = balance.asset
        key = (asset.pk, kind)
        if key not in marks:
            versions = [r for r in history.rules.get(asset.pk, []) if r.effective_from <= day]
            candidates, missed = disclosure_gaps(
                asset, kind, day, prices.get(key), versions, calendars[kind]
            )
            if missed >= MAX_MISSED:
                prices.pop(key, None)
            price = prices.get(key)
            fx = fx_quotes.get(asset.currency)
            marks[key] = OpeningMark(
                asset=asset.pk,
                kind=kind,
                currency=asset.currency,
                shares="0",
                price=str(price.price) if price else None,
                price_days=sorted(str(d) for _, _, d in candidates),
                needs_fx=needs_fx(asset.currency, day, fx.date if fx else None),
                rate=str(rates[asset.currency]) if asset.currency in rates else None,
                rate_date=str(fx.date) if fx else None,
            )
            if len(candidates) > missed:
                marks[key]["awaiting_release"] = True
            if missed or price is None or marks[key]["needs_fx"]:
                provisional.add(key)
    return MarketMarks(
        marks, provisional, prices, rates, any(c.expired for c in calendars.values())
    )


def opening_marks(
    ledger: Ledger,
    market: dict[MarkKey, OpeningMark],
) -> list[OpeningMark]:
    """Value newly imported shares at the same closing marks as the snapshot."""
    shares: dict[MarkKey, Decimal] = defaultdict(Decimal)
    for event in ledger.settlements:
        tx = event.order
        if event.day == ledger.day and tx.type == Transaction.Type.OPENING_BALANCE and event.shares:
            shares[tx.asset_id, price_kind(tx.venue)] += event.shares
    marks: list[OpeningMark] = []
    for key, quantity in shares.items():
        mark = market[key].copy()
        mark["shares"] = str(quantity)
        marks.append(mark)
    return marks
