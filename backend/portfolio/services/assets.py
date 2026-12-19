"""共享资产的近期价格与当前账本的持仓、收益和交易。"""

from datetime import datetime, timedelta

from django.contrib.auth.models import User

from market_data.models import Asset, AssetPrice
from portfolio.domain.position import percentage
from portfolio.services.book import ValuedBook, value_book
from transactions.queries import recent_asset_transactions


def _asset_totals(book: ValuedBook) -> dict[str, object] | None:
    """已清仓渠道的已实现收益仍计入合计。缺行情时只显示可估值部分。"""
    if not book.rows:
        return None
    totals = book.totals
    valued = any(row.market_value is not None for row in book.rows)
    complete = not (totals.missing_price or totals.missing_fx)
    return {
        "shares": sum(row.shares for row in book.rows),
        "remaining_cost": totals.remaining_cost if valued else None,
        "market_value": totals.market_value if valued else None,
        "holding_gain": totals.holding_gain if valued else None,
        "holding_gain_pct": totals.holding_gain_pct,
        "total_gain": totals.holding_gain + totals.realized_gain if complete else None,
        "cumulative_gain_pct": percentage(totals.gain_since_open, totals.invested_cost)
        if complete
        else None,
        "missing_price": totals.missing_price,
        "missing_fx": totals.missing_fx,
    }


def asset_detail(user: User, asset: Asset, as_of: datetime) -> dict[str, object]:
    """交易与年化收益只使用该用户在当前资产上的现金流。"""
    book = value_book(user, as_of, asset=asset, group="channel")
    day = book.ledger.day
    prices: dict[str, list[AssetPrice]] = {kind: [] for kind in AssetPrice.Kind.values}
    for price in asset.prices.filter(date__range=(day - timedelta(days=29), day)).order_by("-date"):
        prices[price.kind].append(price)
    return {
        "asset": asset,
        "prices": prices,
        "holdings": book.rows or None,
        "totals": _asset_totals(book),
        "recent_transactions": recent_asset_transactions(user, asset),
        "annualized_return": book.annualized_return,
    }
