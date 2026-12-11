"""持仓管理 API 接口。"""

import logging
from datetime import date
from decimal import Decimal
from typing import Any, NamedTuple, cast

from django.contrib.auth.models import User
from django.db import models
from django.db.models import Case, F, Sum, When
from django.utils import timezone
from drf_spectacular.utils import OpenApiParameter, extend_schema
from rest_framework import generics, permissions, status
from rest_framework.exceptions import APIException
from rest_framework.pagination import PageNumberPagination
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.views import APIView

from portfolio.domain.position import PositionTotals, calculate_positions
from portfolio.models import Asset, AssetPrice, Channel, DailySnapshot, FxRate, Transaction
from portfolio.serializers import (
    AssetSerializer,
    ChannelSerializer,
    PositionPaginatedResponseSerializer,
    PositionSerializer,
    PositionTotalsSerializer,
    SummarySerializer,
    SyncPricesResponseSerializer,
)

logger = logging.getLogger(__name__)


def _current_user(request: Request) -> User:
    """当前登录用户（permission_classes 已保证不是匿名）。"""
    return cast(User, request.user)


def _promote_default(user: User) -> Channel | None:
    """没有可用的默认渠道时，把默认顺延给创建时间最早的非归档渠道。

    归档、取消归档、删除都会让「默认」失效，统一走这里补齐，避免出现
    「归档渠道仍是默认」或「有可用渠道却没有默认」的状态。历史数据里若已存在
    「归档的默认渠道」，这里顺带清掉默认标记再补一个。

    返回被补成默认的渠道（没有补则返回 None），调用方据此同步响应体。
    """
    if Channel.objects.filter(user=user, is_default=True, is_archived=False).exists():
        return None
    # 唯一约束只允许一个默认渠道，先把落在归档渠道上的默认标记清掉才能补新的
    Channel.objects.filter(user=user, is_default=True).update(is_default=False)
    candidate = Channel.objects.filter(user=user, is_archived=False).order_by("created_at").first()
    if candidate is not None:
        candidate.is_default = True
        candidate.save(update_fields=["is_default"])
    return candidate


class ChannelInUseError(APIException):
    """渠道仍被交易或定投引用，不能删除（409）。"""

    status_code = status.HTTP_409_CONFLICT
    default_detail = "该渠道有关联的定投计划或交易记录，只能归档"
    default_code = "channel_in_use"


class AssetListCreateView(generics.ListCreateAPIView[Asset]):
    """资产搜索与新建。

    GET  /api/portfolio/assets/?q=     模糊匹配 code 与 name，分页
    POST /api/portfolio/assets/        手工新建资产
    """

    serializer_class = AssetSerializer
    permission_classes = [permissions.IsAuthenticated]

    def get_queryset(self) -> models.QuerySet[Asset, Asset]:
        """按搜索词过滤。"""
        qs = Asset.objects.all()
        q = self.request.query_params.get("q")
        if q:
            qs = qs.filter(models.Q(code__icontains=q) | models.Q(name__icontains=q))
        return qs.order_by("code")

    def create(self, request: Request, *args: Any, **kwargs: Any) -> Response:
        """手工新建资产，code 重复返回 409。"""
        code = cast(dict[str, Any], request.data).get("code")
        if code and Asset.objects.filter(code=code).exists():
            return Response(
                {"detail": f"资产代码 {code} 已存在"},
                status=status.HTTP_409_CONFLICT,
            )
        return super().create(request, *args, **kwargs)


class ChannelListCreateView(generics.ListCreateAPIView[Channel]):
    """渠道列表与新建。

    GET  /api/portfolio/channels/                按当前用户过滤，include_archived 默认 true
    POST /api/portfolio/channels/                新建渠道；列表为空时自动设为默认
    """

    serializer_class = ChannelSerializer
    permission_classes = [permissions.IsAuthenticated]

    def get_queryset(self) -> models.QuerySet[Channel, Channel]:
        """按当前用户过滤。"""
        qs = Channel.objects.filter(user=_current_user(self.request))
        if self.request.query_params.get("include_archived", "1") != "1":
            qs = qs.filter(is_archived=False)
        return qs.order_by("-is_default", "name")

    def perform_create(  # type: ignore[override]
        self, serializer: ChannelSerializer
    ) -> None:
        """新建渠道：默认由服务端推导，用户还没有默认时自动补一个。

        ``is_default`` 可写但不由客户端决定（否则会撞唯一约束），因此强制先写
        false，再交给 ``_promote_default`` 补齐。
        """
        user = _current_user(self.request)
        channel = serializer.save(user=user, is_default=False)
        promoted = _promote_default(user)
        if promoted is not None and promoted.pk == channel.pk:
            channel.is_default = True


class ChannelDetailView(generics.RetrieveUpdateDestroyAPIView[Channel]):
    """渠道改名、设默认、归档、删除。

    PATCH  /api/portfolio/channels/{id}/   改名 / 设默认 / 切换归档
    DELETE /api/portfolio/channels/{id}/   删除：有引用（交易或定投计划）返回 409

    默认渠道必须指向未归档渠道：归档默认渠道时自动顺延给最早的非归档渠道，
    归档渠道不能设为默认，默认渠道也不能直接取消。
    """

    serializer_class = ChannelSerializer
    permission_classes = [permissions.IsAuthenticated]

    def get_queryset(self) -> models.QuerySet[Channel, Channel]:
        """只返回当前用户的渠道。"""
        return Channel.objects.filter(user=_current_user(self.request))

    def perform_update(  # type: ignore[override]
        self, serializer: ChannelSerializer
    ) -> None:
        """改为默认时取消其他默认；归档默认渠道时把默认顺延出去。"""
        user = _current_user(self.request)
        instance = cast(Channel, serializer.instance)
        was_default = instance.is_default
        if serializer.validated_data.get("is_default"):
            Channel.objects.filter(user=user, is_default=True).exclude(pk=instance.pk).update(
                is_default=False
            )
        channel = serializer.save()
        if was_default and channel.is_archived:
            channel.is_default = False
            channel.save(update_fields=["is_default"])
        promoted = _promote_default(user)
        if promoted is not None and promoted.pk == channel.pk:
            channel.is_default = True

    def perform_destroy(self, instance: Channel) -> None:
        """检查引用后删除；删除默认渠道时默认顺延给最早的非归档渠道。"""
        if instance.sip_plans.exists() or instance.transactions.exists():
            raise ChannelInUseError
        user = _current_user(self.request)
        instance.delete()
        _promote_default(user)


class SyncPricesView(APIView):
    """手动触发价格与汇率同步。

    POST /api/portfolio/assets/sync/  返回同步结果与成功 / 失败清单
    """

    permission_classes = [permissions.IsAuthenticated]

    @extend_schema(
        responses={200: SyncPricesResponseSerializer},
        description=(
            "手动触发持仓资产的最新价格与外币汇率同步。"
            "返回两个数据源的同步结果（成功/失败计数与失败清单），以及同步截止时间 as_of。"
        ),
    )
    def post(self, request: Request) -> Response:
        """执行同步并返回结果。

        数据源的适配在后续步骤实现，当前返回空结果骨架，
        让设置页的「立即同步」按钮可以调通。
        """
        price_result = self._sync_prices()
        fx_result = self._sync_fx()
        return Response(
            {
                "price": price_result,
                "fx": fx_result,
                "as_of": timezone.localtime().isoformat(),
            }
        )

    def _sync_prices(self) -> dict[str, object]:
        """价格同步（一期返回空成功）。"""
        logger.info("价格同步：适配器未实现，返回空结果")
        return {"success": 0, "failed": 0, "failures": []}

    def _sync_fx(self) -> dict[str, object]:
        """汇率同步（一期返回空成功）。"""
        logger.info("汇率同步：适配器未实现，返回空结果")
        return {"success": 0, "failed": 0}


class _MarketValueResult(NamedTuple):
    """``_calc_total_market_value`` 的返回结构。"""

    total: Decimal
    price_missing: int
    fx_missing: int


class SummaryView(APIView):
    """总览数字与提示位。

    GET /api/portfolio/summary/

    快照数据优先读取 ``DailySnapshot``，无快照时返回零值或 null。
    市值从已确认交易的持仓聚合得出，已清仓不计入。
    """

    permission_classes = [permissions.IsAuthenticated]

    @extend_schema(
        responses={200: SummarySerializer},
        description=(
            "返回总览页所需的全部聚合数字：总市值、当日涨跌（来自快照差分）、累计收益、"
            "在途金额、持仓天数、年化收益（暂为 null），以及价格/汇率数据新鲜度与缺口计数。"
        ),
    )
    def get(self, request: Request) -> Response:
        """聚合总览数据。"""
        user = _current_user(request)
        today = timezone.localdate()

        # ---- 快照 ----
        latest = DailySnapshot.objects.filter(user=user).order_by("-date").first()

        daily_gain: str | None
        daily_gain_pct: str | None
        if latest is not None and latest.daily_gain is not None:
            daily_gain = str(latest.daily_gain)
            dgp = latest.daily_gain_pct
            daily_gain_pct = str(dgp) if dgp is not None else None
        else:
            daily_gain = None
            daily_gain_pct = None

        if latest is not None:
            total_gain = latest.holding_gain + latest.realized_gain
            cost_basis = latest.remaining_cost
            in_transit = latest.in_transit
        else:
            total_gain = Decimal("0.00")
            cost_basis = Decimal("0.00")
            in_transit = Decimal("0.00")

        total_gain_pct: str | None
        if cost_basis > 0:
            total_gain_pct = str(round(total_gain / cost_basis * 100, 2))
        else:
            total_gain_pct = None

        # ---- 市值（从已确认交易聚合），同时得出缺价/缺汇率计数 ----
        mv_result = _calc_total_market_value(user)

        # ---- 持仓天数 ----
        holding_days = _calc_holding_days(user, today)

        # ---- 数据新鲜度 ----
        price_as_of = AssetPrice.objects.aggregate(d=models.Max("date"))["d"]
        fx_as_of = FxRate.objects.aggregate(d=models.Max("date"))["d"]

        return Response(
            {
                "total_market_value": str(mv_result.total),
                "daily_gain": daily_gain,
                "daily_gain_pct": daily_gain_pct,
                "total_gain": str(total_gain),
                "total_gain_pct": total_gain_pct,
                "cost_basis": str(cost_basis),
                "in_transit": str(in_transit),
                "holding_days": holding_days,
                "annualized_return": None,
                "price_as_of": str(price_as_of) if price_as_of else None,
                "fx_as_of": str(fx_as_of) if fx_as_of else None,
                "price_missing": mv_result.price_missing,
                "fx_missing": mv_result.fx_missing,
            }
        )


# ---- 纯函数（模块级，方便单测） ----


def _calc_total_market_value(user: User) -> _MarketValueResult:
    """汇总已确认持仓的 CNY 市值，同时统计缺价与缺汇率行数。

    五个口径要点：
    1. 净份额用 ``Case/When`` 区分正负方向，而不是 ``Sum(shares)``；
    2. 价格按场所取 kind（场内 → close，场外 → nav）；
    3. 资产 / 价格 / 汇率批量查询，避免 N+1；
    4. 缺价或缺汇率行不静默跳过，计入 ``price_missing`` / ``fx_missing``。
    """
    # -- 1. 按 (asset, channel, venue) 分组，用 Case/When 算净份额 --
    pos_list = list(
        Transaction.objects.filter(user=user, status=Transaction.Status.CONFIRMED)
        .values("asset", "channel", "venue")
        .annotate(
            net_shares=Sum(
                Case(
                    # sell 的 shares >=0，需要取反
                    When(type=Transaction.Type.SELL, then=-F("shares")),
                    # cash_dividend 始终 share=0，但显式给出 0 以免语义不清
                    When(type=Transaction.Type.CASH_DIVIDEND, then=Decimal("0")),
                    # buy / opening_balance / transfer_in / reinvest_dividend 为正
                    # transfer_out / share_adjustment shares 可能已是负，直接加
                    default=F("shares"),
                    output_field=models.DecimalField(max_digits=18, decimal_places=4),
                )
            )
        )
        .filter(net_shares__gt=0)
        .order_by("asset", "channel", "venue")
    )

    if not pos_list:
        return _MarketValueResult(Decimal("0.00"), 0, 0)

    # -- 2. 批量加载资产 --
    asset_ids = {p["asset"] for p in pos_list}
    assets_by_id = Asset.objects.in_bulk(asset_ids)

    # -- 3. 批量加载最新价格 (asset, kind) → price --
    price_rows = (
        AssetPrice.objects.filter(asset_id__in=asset_ids)
        .order_by("asset", "kind", "-date")
        .only("asset_id", "kind", "price", "date")
    )
    latest_prices: dict[tuple[int, str], Decimal] = {}
    for pr in price_rows:
        key = (pr.asset_id, pr.kind)
        if key not in latest_prices:
            latest_prices[key] = pr.price

    # -- 4. 批量加载汇率 --
    foreign_currencies: set[str] = {
        a.currency for a in assets_by_id.values() if a.currency != "CNY"
    }
    fx_rates: dict[str, FxRate] = {}
    for cur in foreign_currencies:
        fx = FxRate.objects.filter(base=cur, quote="CNY").order_by("-date").only("rate").first()
        if fx is not None:
            fx_rates[cur] = fx

    # -- 5. 逐行累加市值并统计缺口 --
    total = Decimal("0.00")
    price_missing = 0
    fx_missing = 0

    for pos in pos_list:
        asset_id = pos["asset"]
        asset = assets_by_id.get(asset_id)
        if asset is None:
            continue

        # 按场所选价格 kind（场内 close、场外 nav）
        venue = pos["venue"]
        kind = AssetPrice.Kind.CLOSE if venue == Transaction.Venue.EXCHANGE else AssetPrice.Kind.NAV
        price = latest_prices.get((asset_id, kind))
        if price is None:
            price_missing += 1
            continue

        shares = cast(Decimal, pos["net_shares"])

        if asset.currency == "CNY":
            total += shares * price
        else:
            fx = fx_rates.get(asset.currency)
            if fx is None:
                fx_missing += 1
                continue
            total += shares * price * fx.rate

    return _MarketValueResult(
        total=total.quantize(Decimal("0.01")),
        price_missing=price_missing,
        fx_missing=fx_missing,
    )


def _calc_holding_days(user: User, today: date) -> int:
    """从首笔已确认交易的交易日到今天的天数。"""
    first = (
        Transaction.objects.filter(
            user=user,
            status=Transaction.Status.CONFIRMED,
        )
        .order_by("trade_date")
        .only("trade_date")
        .first()
    )
    if first is None:
        return 0
    return (today - first.trade_date).days


# ---------------------------------------------------------------------------
# 持仓列表
# ---------------------------------------------------------------------------

ORDERING_MAP: dict[str, str] = {
    "asset_name": "sort_key_asset_name",
    "shares": "sort_key_shares",
    "market_value": "sort_key_market_value",
    "holding_gain": "sort_key_holding_gain",
    "holding_gain_pct": "sort_key_holding_gain_pct",
    "channel_name": "sort_key_channel_name",
}
DEFAULT_ORDERING = "-market_value"


def _parse_ordering(raw: str | None) -> tuple[str, bool]:
    """解析排序参数，返回 (sort_key, reverse)。"""
    if not raw:
        raw = DEFAULT_ORDERING
    reverse = raw.startswith("-")
    field = raw.lstrip("-")
    sort_key = ORDERING_MAP.get(field, "sort_key_market_value")
    return sort_key, reverse


class PositionPagination(PageNumberPagination):
    """持仓分页：响应体追加 ``totals``。

    注意 totals 已经在上层算好了，这里只负责把序列化结果挂到响应里。
    """

    page_size = 20
    page_size_query_param = "page_size"

    def __init__(self, totals: PositionTotals | None = None) -> None:
        """存储 totals，供 ``get_paginated_response`` 注入响应。"""
        super().__init__()
        self._totals = totals

    def get_paginated_response(self, data: list[Any]) -> Response:
        """在标准分页结构外追加 ``totals`` 字段。"""
        assert self.page is not None, (
            "paginate_queryset must be called before get_paginated_response"
        )
        return Response(
            {
                "count": self.page.paginator.count,
                "next": self.get_next_link(),
                "previous": self.get_previous_link(),
                "results": data,
                "totals": PositionTotalsSerializer(self._totals).data if self._totals else None,
            }
        )


class PositionListView(APIView):
    """持仓列表（分页、排序、分组）。

    GET /api/portfolio/positions/
    """

    permission_classes = [permissions.IsAuthenticated]

    @extend_schema(
        responses={200: PositionPaginatedResponseSerializer},
        parameters=[
            OpenApiParameter(
                name="ordering",
                description="排序字段：market_value | holding_gain | holding_gain_pct | "
                "asset_name | shares | channel_name，前加 - 倒序",
                required=False,
                type=str,
            ),
            OpenApiParameter(
                name="include_zero",
                description="是否包含 0 份额行（已清仓持仓），默认 false",
                required=False,
                type=bool,
            ),
            OpenApiParameter(
                name="group",
                description="分组方式：asset（默认）或 channel",
                required=False,
                type={"type": "string", "enum": ["asset", "channel"]},
            ),
        ],
        description=(
            "返回当前用户全部持仓行，支持分页、排序与按资产/渠道分组。"
            "响应额外包含 totals（全量合计，不受分页影响）。"
        ),
    )
    def get(self, request: Request) -> Response:
        """计算持仓并分页返回。"""
        user = _current_user(request)
        today = timezone.localdate()

        # 1. include_zero —— 下传到重放层
        include_zero = request.query_params.get("include_zero", "0") == "1"

        # 2. 计算持仓
        rows, totals = calculate_positions(user, today, include_zero=include_zero)

        # 3. group —— 决定次级排序键，让同组行聚在一起
        group = request.query_params.get("group", "asset")
        secondary_key: str
        if group == "channel":
            secondary_key = "sort_key_channel_name"
        else:
            secondary_key = "sort_key_asset_name"

        # 4. 排序：先按次级键稳定排序，再按主键排序，保证同主键下行按组聚集
        sort_key, reverse = _parse_ordering(request.query_params.get("ordering"))
        rows.sort(key=lambda r: getattr(r, secondary_key))
        rows.sort(key=lambda r: getattr(r, sort_key), reverse=reverse)

        # 5. 分页
        paginator = PositionPagination(totals=totals)
        page = paginator.paginate_queryset(rows, request)
        if page is not None:
            return paginator.get_paginated_response(
                cast(list[Any], PositionSerializer(page, many=True).data)
            )

        return Response(
            {
                "count": len(rows),
                "next": None,
                "previous": None,
                "results": cast(list[Any], PositionSerializer(rows, many=True).data),
                "totals": PositionTotalsSerializer(totals).data,
            }
        )
