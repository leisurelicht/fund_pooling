"""持仓重放：从已确认交易逐笔回放，得出每笔持仓的份额、成本、收益。

纯函数，不依赖 Django request/response 层，方便单测。
"""

from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from django.utils import timezone

from portfolio.models import Asset, AssetPrice, Channel, FxRate, Transaction


@dataclass
class PositionRow:
    """单条持仓行，字段与架构 §5.5 对齐。"""

    asset_code: str
    asset_name: str
    asset_type: str
    channel_id: int | None
    channel_name: str | None
    venue: str
    currency: str
    shares: Decimal
    cost_per_share: Decimal | None
    remaining_cost: Decimal
    remaining_cost_original: Decimal
    cost_fx_rate: Decimal
    latest_price: Decimal | None
    price_date: str | None
    market_value: Decimal | None
    market_value_original: Decimal | None
    holding_gain: Decimal | None
    holding_gain_pct: Decimal | None
    cumulative_gain_pct: Decimal | None
    realized_gain: Decimal
    holding_days: int
    weight: Decimal | None
    fee_total: Decimal

    # 排序/分组用（不序列化出去）
    sort_key_market_value: Decimal = Decimal("0")
    sort_key_holding_gain: Decimal = Decimal("0")
    sort_key_holding_gain_pct: Decimal = Decimal("0")
    sort_key_asset_name: str = ""
    sort_key_shares: Decimal = Decimal("0")
    sort_key_channel_name: str = ""


@dataclass
class PositionTotals:
    """全量合计（不受分页影响）。"""

    count: int
    market_value: Decimal
    remaining_cost: Decimal
    holding_gain: Decimal
    holding_gain_pct: Decimal | None
    missing_price: int
    missing_fx: int


def calculate_positions(  # noqa: PLR0912
    user: Any, today: Any = None
) -> tuple[list["PositionRow"], "PositionTotals"]:
    """计算用户当前全部持仓行与合计。

    Args:
        user: 目标用户（Django User）。
        today: ``datetime.date``，缺省取当天。用于 holding_days 和价格日期比较。

    Returns:
        (rows, totals)：rows 按默认排序（市值降序），totals 为全量合计。
    """
    if today is None:
        today = timezone.localdate()

    # -- 第 1 步：按 (asset, channel, venue) 分组，批量取交易与关联数据 --
    tx_qs = (
        Transaction.objects.filter(user=user, status=Transaction.Status.CONFIRMED)
        .select_related("asset", "channel")
        .order_by("asset", "channel", "venue", "trade_date", "created_at")
    )

    # 按分组键把交易收集到 bucket 里
    buckets: dict[tuple[int, int | None, str], list[Transaction]] = {}
    all_asset_ids: set[int] = set()
    all_channel_ids: set[int] = set()

    for tx in tx_qs:
        key = (tx.asset_id, tx.channel_id, tx.venue)
        buckets.setdefault(key, []).append(tx)
        all_asset_ids.add(tx.asset_id)
        all_channel_ids.add(tx.channel_id)

    if not buckets:
        return [], PositionTotals(0, Decimal("0.00"), Decimal("0.00"), Decimal("0.00"), None, 0, 0)

    # -- 第 2 步：批量加载资产 / 渠道 / 价格 / 汇率 --
    assets_by_id = Asset.objects.in_bulk(all_asset_ids)
    channels_by_id = Channel.objects.in_bulk(all_channel_ids)

    price_rows = (
        AssetPrice.objects.filter(asset_id__in=all_asset_ids)
        .order_by("asset", "kind", "-date")
        .only("asset_id", "kind", "price", "date")
    )
    latest_prices: dict[tuple[int, str], tuple[Decimal, str]] = {}
    for pr in price_rows:
        price_key = (pr.asset_id, pr.kind)
        if price_key not in latest_prices:
            latest_prices[price_key] = (pr.price, str(pr.date))

    foreign_currencies: set[str] = {
        a.currency for a in assets_by_id.values() if a.currency != "CNY"
    }
    fx_by_currency: dict[str, FxRate] = {}
    for cur in foreign_currencies:
        fx = FxRate.objects.filter(base=cur, quote="CNY").order_by("-date").only("rate").first()
        if fx is not None:
            fx_by_currency[cur] = fx

    # -- 第 3 步：逐 bucket 重放交易，计算成本与收益 --
    rows: list[PositionRow] = []

    for (asset_id, channel_id, venue), txs in buckets.items():
        asset = assets_by_id.get(asset_id)
        if asset is None:
            continue
        channel = channels_by_id.get(channel_id) if channel_id is not None else None

        row = _replay_bucket(asset, channel, venue, txs, latest_prices, fx_by_currency, today)
        if row is not None:
            rows.append(row)

    # -- 第 4 步：计算权重 --
    total_mv = sum((r.market_value or Decimal("0.00")) for r in rows)
    for r in rows:
        if total_mv > 0 and r.market_value is not None and r.market_value > 0:
            r.weight = (r.market_value / total_mv * 100).quantize(Decimal("0.01"))
        else:
            r.weight = Decimal("0.00")

    # -- 第 5 步：合计 --
    totals = _build_totals(rows)

    # 默认排序：市值降序
    rows.sort(key=lambda r: r.sort_key_market_value, reverse=True)

    return rows, totals


# ---------------------------------------------------------------------------


def _replay_bucket(  # noqa: PLR0913,PLR0912,PLR0915,PLR0917
    asset: Asset,
    channel: Channel | None,
    venue: str,
    txs: list[Transaction],
    latest_prices: dict[tuple[int, str], tuple[Decimal, str]],
    fx_by_currency: dict[str, FxRate],
    today: Any,
) -> PositionRow | None:
    """重放一组 (asset, channel, venue) 的交易，返回一条持仓行。

    份额为 0 时返回 None（已清仓）。
    """
    shares = Decimal("0.00")
    cost_cny = Decimal("0.00")
    cost_original = Decimal("0.00")
    realized_gain = Decimal("0.00")
    opening_realized_gain = Decimal("0.00")
    fee_total = Decimal("0.00")
    first_trade_date = txs[0].trade_date if txs else None

    for tx in txs:
        tx_type = tx.type
        tx_shares = tx.shares
        tx_amount = tx.amount
        tx_fx = tx.fx_rate
        tx_fee = tx.fee

        fee_total += tx_fee

        if tx_type in (
            Transaction.Type.BUY,
            Transaction.Type.OPENING_BALANCE,
            Transaction.Type.REINVEST_DIVIDEND,
            Transaction.Type.TRANSFER_IN,
        ):
            # 增加份额与成本
            shares += tx_shares
            cost_cny += tx_amount * tx_fx
            cost_original += tx_amount
            if tx_type == Transaction.Type.OPENING_BALANCE and tx.realized_gain is not None:
                opening_realized_gain += tx.realized_gain

        elif tx_type == Transaction.Type.SELL:
            # 加权平均减少成本
            if shares > 0 and tx_shares > 0:
                sell_ratio = tx_shares / shares
                cost_reduced_cny = cost_cny * sell_ratio
                cost_cny -= cost_reduced_cny
                cost_original -= cost_original * sell_ratio
                realized_gain += tx_amount * tx_fx - cost_reduced_cny - tx_fee
            shares -= tx_shares

        elif tx_type == Transaction.Type.TRANSFER_OUT:
            # 转出：只减份额与成本，不记收益
            abs_shares = abs(tx_shares)
            if shares > 0 and abs_shares > 0:
                ratio = abs_shares / shares
                cost_cny -= cost_cny * ratio
                cost_original -= cost_original * ratio
            shares += tx_shares  # transfer_out shares 为负

        elif tx_type == Transaction.Type.SHARE_ADJUSTMENT:
            # 份额调整可为正或负，按比例调成本
            if shares > 0 and tx_shares != 0:
                ratio = abs(tx_shares) / shares
                cost_cny += cost_cny * ratio * (1 if tx_shares > 0 else -1)
                cost_original += cost_original * ratio * (1 if tx_shares > 0 else -1)
            shares += tx_shares

        elif tx_type == Transaction.Type.CASH_DIVIDEND:
            # 现金分红直接计入已实现收益
            realized_gain += tx_amount * tx_fx

    # 已清仓
    if shares <= 0:
        return None

    # ---- 价格 ----
    kind = AssetPrice.Kind.CLOSE if venue == Transaction.Venue.EXCHANGE else AssetPrice.Kind.NAV
    price_info = latest_prices.get((asset.pk, kind))
    latest_price: Decimal | None = None
    price_date: str | None = None
    if price_info is not None:
        latest_price, price_date = price_info

    # ---- 汇率 ----
    fx_rate = Decimal("1.0")
    if asset.currency != "CNY" and asset.currency in fx_by_currency:
        fx_rate = fx_by_currency[asset.currency].rate

    # ---- 市值 ----
    market_value_cny: Decimal | None = None
    market_value_original: Decimal | None = None
    if latest_price is not None:
        market_value_original = shares * latest_price
        market_value_cny = market_value_original * fx_rate

    # ---- 成本 ----
    cost_per_share = (cost_original / shares).quantize(Decimal("0.0001")) if shares > 0 else None

    remaining_cost_cny = cost_cny.quantize(Decimal("0.01"))
    remaining_cost_original = cost_original.quantize(Decimal("0.01"))

    cost_fx_rate_val = (
        (cost_cny / cost_original).quantize(Decimal("0.000001"))
        if cost_original > 0
        else Decimal("1.0")
    )

    # ---- 收益 ----
    holding_gain: Decimal | None = None
    holding_gain_pct: Decimal | None = None
    if market_value_cny is not None and cost_cny > 0:
        holding_gain = (market_value_cny - cost_cny).quantize(Decimal("0.01"))
        holding_gain_pct = (holding_gain / cost_cny * 100).quantize(Decimal("0.01"))

    cumulative_gain_pct: Decimal | None = None
    # cumulative = (holding_gain + realized_gain - opening_realized_gain) /
    #              (remaining_cost + cost_of_sold) * 100
    # 考虑到 cost_of_sold 需要跨 bucket 追踪，初版留空
    # 后续可加一个两阶段计算（先算所有 bucket 的已实现+已实现比，再回填）

    # ---- 持仓天数 ----
    holding_days = (today - first_trade_date).days if first_trade_date else 0

    return PositionRow(
        asset_code=asset.code,
        asset_name=asset.name,
        asset_type=asset.type,
        channel_id=channel.pk if channel else None,
        channel_name=channel.name if channel else None,
        venue=venue,
        currency=asset.currency,
        shares=shares.quantize(Decimal("0.0001")),
        cost_per_share=cost_per_share,
        remaining_cost=remaining_cost_cny,
        remaining_cost_original=remaining_cost_original,
        cost_fx_rate=cost_fx_rate_val,
        latest_price=latest_price.quantize(Decimal("0.0001")) if latest_price else None,
        price_date=price_date,
        market_value=market_value_cny.quantize(Decimal("0.01")) if market_value_cny else None,
        market_value_original=(
            market_value_original.quantize(Decimal("0.01")) if market_value_original else None
        ),
        holding_gain=holding_gain,
        holding_gain_pct=holding_gain_pct,
        cumulative_gain_pct=cumulative_gain_pct,
        realized_gain=realized_gain.quantize(Decimal("0.01")),
        holding_days=holding_days,
        weight=None,  # 由外层统一算
        fee_total=fee_total.quantize(Decimal("0.01")),
        # 排序键
        sort_key_market_value=market_value_cny or Decimal("0"),
        sort_key_holding_gain=holding_gain or Decimal("0"),
        sort_key_holding_gain_pct=holding_gain_pct or Decimal("0"),
        sort_key_asset_name=asset.name or "",
        sort_key_shares=shares,
        sort_key_channel_name=channel.name if channel else "",
    )


def _build_totals(rows: list[PositionRow]) -> PositionTotals:
    """计算全量合计（包括缺价/缺汇率计数）。"""
    total_mv = Decimal("0.00")
    total_cost = Decimal("0.00")
    total_gain = Decimal("0.00")
    missing_price = 0
    missing_fx = 0

    for r in rows:
        if r.market_value is not None:
            total_mv += r.market_value
            total_cost += r.remaining_cost
            total_gain += r.holding_gain or Decimal("0.00")
        elif r.latest_price is None:
            missing_price += 1
        else:
            missing_fx += 1

    total_gain_pct = None
    if total_cost > 0:
        total_gain_pct = (total_gain / total_cost * 100).quantize(Decimal("0.01"))

    return PositionTotals(
        count=len(rows),
        market_value=total_mv.quantize(Decimal("0.01")),
        remaining_cost=total_cost.quantize(Decimal("0.01")),
        holding_gain=total_gain.quantize(Decimal("0.01")),
        holding_gain_pct=total_gain_pct,
        missing_price=missing_price,
        missing_fx=missing_fx,
    )
