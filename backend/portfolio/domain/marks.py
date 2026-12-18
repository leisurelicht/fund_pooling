"""按持仓场所选择行情，保留估值和历史回补所需的价格及汇率依据。"""

from collections import defaultdict
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal

from market_data.calendar import Calendar
from market_data.models import AssetPrice, AssetRule, FxRate
from market_data.services.disclosure import MAX_MISSED, disclosure_gaps
from portfolio.domain.valuation import OpeningMark, needs_fx
from transactions.domain.balances import Balance
from transactions.domain.ledger import Ledger
from transactions.models import Transaction

type MarkKey = tuple[int, str]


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


def load_marks(balances: list[Balance], day: date, *, as_of: datetime) -> MarketMarks:
    """批量读取各资产的价格、汇率、产品规则，并按披露日历判断过期与缺口。"""
    assets = {b.asset.pk: b.asset for b in balances}
    prices = {
        (p.asset_id, p.kind): p
        for p in AssetPrice.objects.filter(asset_id__in=assets.keys(), date__lte=day)
        .order_by("asset_id", "kind", "-date")
        .distinct("asset_id", "kind")
    }
    fx_quotes = {
        r.base: r
        for r in FxRate.objects.filter(
            base__in={b.asset.currency for b in balances if b.asset.currency != "CNY"},
            quote="CNY",
            date__lte=day,
        )
        .order_by("base", "-date")
        .distinct("base")
    }
    rates = {base: quote.rate for base, quote in fx_quotes.items()}
    rates["CNY"] = Decimal(1)
    versions: dict[int, list[AssetRule]] = defaultdict(list)
    for rule in AssetRule.objects.filter(asset_id__in=assets.keys(), effective_from__lte=day):
        versions[rule.asset_id].append(rule)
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
            candidates, missed = disclosure_gaps(
                asset, kind, day, prices.get(key), versions[asset.pk], calendars[kind]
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
