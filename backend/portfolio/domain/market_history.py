"""单日和区间估值共用的行情读取，生命周期限于一次一致性读取。"""

from bisect import bisect_right
from collections import defaultdict
from dataclasses import dataclass
from datetime import date

from market_data.models import Asset, AssetPrice, AssetRule, FxRate

type MarkKey = tuple[int, str]


def latest[T: (AssetPrice, FxRate)](quotes: list[T], day: date) -> T | None:
    """只选用估值日及以前的最后一条记录。"""
    index = bisect_right(quotes, day, key=lambda quote: quote.date)
    return quotes[index - 1] if index else None


@dataclass
class MarketHistory:
    """各序列含区间首日可见的最新报价及之后的变化，规则按生效日倒序。"""

    prices: dict[MarkKey, list[AssetPrice]]
    rates: dict[str, list[FxRate]]
    rules: dict[int, list[AssetRule]]


def load_market_history(assets: dict[int, Asset], start: date, end: date) -> MarketHistory:
    """用 DISTINCT ON 取期初报价，避免加载区间之前的整段历史。"""
    prices: dict[MarkKey, list[AssetPrice]] = defaultdict(list)
    rates: dict[str, list[FxRate]] = defaultdict(list)
    rules: dict[int, list[AssetRule]] = defaultdict(list)
    price_rows = AssetPrice.objects.filter(asset_id__in=assets.keys())
    rate_rows = FxRate.objects.filter(
        base__in={a.currency for a in assets.values() if a.currency != "CNY"}, quote="CNY"
    )
    for price in (
        price_rows.filter(date__lte=start)
        .order_by("asset_id", "kind", "-date")
        .distinct("asset_id", "kind")
    ):
        prices[price.asset_id, price.kind].append(price)
    for rate in rate_rows.filter(date__lte=start).order_by("base", "-date").distinct("base"):
        rates[rate.base].append(rate)
    if start < end:
        for price in price_rows.filter(date__gt=start, date__lte=end).order_by("date"):
            prices[price.asset_id, price.kind].append(price)
        for rate in rate_rows.filter(date__gt=start, date__lte=end).order_by("date"):
            rates[rate.base].append(rate)
    for rule in AssetRule.objects.filter(asset_id__in=assets.keys(), effective_from__lte=end):
        rules[rule.asset_id].append(rule)
    return MarketHistory(dict(prices), dict(rates), dict(rules))
