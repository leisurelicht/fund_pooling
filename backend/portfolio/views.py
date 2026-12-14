"""持仓管理 API 接口。"""

import re
from collections.abc import Callable, Mapping
from datetime import date, timedelta
from typing import Any, cast

from django.contrib.auth.models import User
from django.core.paginator import Paginator
from django.db import models, transaction
from django.shortcuts import get_object_or_404
from django.utils import timezone
from drf_spectacular.utils import OpenApiParameter, extend_schema, extend_schema_view
from rest_framework import generics, permissions, serializers, status
from rest_framework.exceptions import APIException, ValidationError
from rest_framework.pagination import PageNumberPagination
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.utils.urls import remove_query_param
from rest_framework.views import APIView

from portfolio.asset_detail import AssetDetailSerializer
from portfolio.domain import is_trading_day
from portfolio.domain.ledger import CENT, load_ledger
from portfolio.domain.ledger_writes import LedgerConflict, lock_book
from portfolio.domain.position import (
    PositionRow,
    PositionTotals,
    calculate_positions,
    percentage,
    position_totals,
)
from portfolio.domain.returns import ledger_return
from portfolio.domain.sip_quota import adopt_legacy_slots, confirmed_target_reached
from portfolio.domain.sips import PlanRow, sip_plan_rows
from portfolio.domain.snapshots import current_return, recalculate_range
from portfolio.domain.valuation import SHANGHAI, Calendar
from portfolio.models import (
    Asset,
    AssetPrice,
    Channel,
    DailySnapshot,
    SIPPlan,
    Transaction,
)
from portfolio.quote_sync import sync_quotes
from portfolio.serializers import (
    AssetSerializer,
    ChannelSerializer,
    PositionPaginatedResponseSerializer,
    PositionSerializer,
    PositionTotalsSerializer,
    RecalculateResultSerializer,
    SIPCreateSerializer,
    SIPPlanFilterSerializer,
    SIPPlanSerializer,
    SIPUpdateSerializer,
    SnapshotRangeSerializer,
    SnapshotSerializer,
    SummarySerializer,
    SyncPricesResponseSerializer,
)
from portfolio.transaction_confirm import fingerprint
from portfolio.transaction_entry import TransactionCreateView
from portfolio.transaction_list import (
    TransactionFilters,
    TransactionListRowSerializer,
    transaction_rows,
)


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
        """精确代码排在所有模糊结果之前，其余结果按代码稳定分页。"""
        qs = Asset.objects.all()
        q = self.request.query_params.get("q", "").strip()
        if q:
            matches = qs.filter(models.Q(code__icontains=q) | models.Q(name__icontains=q))
            return matches.order_by(models.Case(models.When(code=q, then=0), default=1), "code")
        return qs.order_by("code")

    def create(self, request: Request, *args: Any, **kwargs: Any) -> Response:
        """手工新建资产，code 重复返回 409。"""
        code = cast(dict[str, Any], request.data).get("code")
        if code and Asset.objects.filter(code=code).exists():
            return Response(
                {"detail": f"资产代码 {code} 已存在"},
                status=status.HTTP_409_CONFLICT,
            )
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        fields = dict(serializer.validated_data)
        code = fields.pop("code")
        asset, created = Asset.objects.get_or_create(code=code, defaults=fields)
        if not created:
            return Response({"detail": f"资产代码 {code} 已存在"}, status=status.HTTP_409_CONFLICT)
        return Response(self.get_serializer(asset).data, status=status.HTTP_201_CREATED)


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

    @transaction.atomic
    def perform_create(  # type: ignore[override]
        self, serializer: ChannelSerializer
    ) -> None:
        """新建渠道：默认由服务端推导，用户还没有默认时自动补一个。

        ``is_default`` 可写但不由客户端决定（否则会撞唯一约束），因此强制先写
        false，再交给 ``_promote_default`` 补齐。
        """
        user = lock_book(_current_user(self.request).pk)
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

    @transaction.atomic
    def update(self, request: Request, *args: Any, **kwargs: Any) -> Response:
        """Serialize archival and default changes with entries before reading the channel."""
        lock_book(_current_user(request).pk)
        return super().update(request, *args, **kwargs)

    @transaction.atomic
    def destroy(self, request: Request, *args: Any, **kwargs: Any) -> Response:
        """Check references and delete under the same owner lock as transaction creation."""
        lock_book(_current_user(request).pk)
        return super().destroy(request, *args, **kwargs)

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


class AssetDetailView(APIView):
    """Return the public asset and the authenticated user's holdings and cash flows."""

    permission_classes = [permissions.IsAuthenticated]

    @extend_schema(responses=AssetDetailSerializer)
    def get(self, request: Request, code: str | None = None) -> Response:
        """Compute the return using only this asset's positions and payments in transit."""
        if code is None:
            code = request.query_params.get("code")
        asset = get_object_or_404(Asset, code=code)
        user = _current_user(request)
        as_of = timezone.now()
        day = timezone.localdate(as_of, timezone=SHANGHAI)
        ledger = load_ledger(user, day, asset=asset)
        rows, _ = calculate_positions(user, day, ledger=ledger, as_of=as_of)
        prices: dict[str, list[AssetPrice]] = {kind: [] for kind in AssetPrice.Kind.values}
        for price in asset.prices.filter(date__range=(day - timedelta(days=29), day)).order_by(
            "-date"
        ):
            prices[price.kind].append(price)
        data = {
            **AssetSerializer(asset).data,
            "prices": prices,
            "holdings": rows or None,
            "recent_transactions": transaction_rows(user, asset=asset)[:10],
            "annualized_return": ledger_return(ledger, rows),
        }
        return Response(AssetDetailSerializer(data).data)


@extend_schema_view(get=extend_schema(parameters=[OpenApiParameter("code", str, required=True)]))
class AssetDetailByCodeView(AssetDetailView):
    """Look up the exact code as query data when a browser would normalize its path."""


class ISODateField(serializers.DateField):
    """Accept only the documented YYYY-MM-DD query representation."""

    def to_internal_value(self, value: Any) -> date:
        """Reject loose date spellings before applying calendar validation."""
        if not isinstance(value, str) or re.fullmatch(r"\d{4}-\d{2}-\d{2}", value) is None:
            raise serializers.ValidationError("日期必须使用 YYYY-MM-DD 格式")
        return super().to_internal_value(value)


class AssetPriceRangeQuerySerializer(serializers.Serializer[Any]):
    """Validate the price series selectors and inclusive calendar date range."""

    kind = serializers.ChoiceField(
        choices=(AssetPrice.Kind.NAV, AssetPrice.Kind.CLOSE), default="nav"
    )
    from_date = ISODateField(required=True)
    to_date = ISODateField(required=True)

    def validate(self, attrs: dict[str, Any]) -> dict[str, Any]:
        """A range must be ordered so every returned array is chronologically meaningful."""
        if attrs["from_date"] > attrs["to_date"]:
            raise serializers.ValidationError({"to_date": "结束日期不能早于开始日期"})
        return attrs


class AssetPriceRangePointSerializer(serializers.ModelSerializer[AssetPrice]):
    """Public time-series point; kind is already fixed by the query selector."""

    class Meta:
        """Serialize the three public fields of each observation."""

        model = AssetPrice
        fields = ["date", "price", "source"]


class AssetPriceRangeView(APIView):
    """Return one asset's actual NAV or close observations in ascending date order."""

    permission_classes = [permissions.IsAuthenticated]

    @extend_schema(
        parameters=[
            OpenApiParameter("kind", str, required=False, enum=["nav", "close"]),
            OpenApiParameter("from", str, required=True, pattern=r"^\d{4}-\d{2}-\d{2}$"),
            OpenApiParameter("to", str, required=True, pattern=r"^\d{4}-\d{2}-\d{2}$"),
        ],
        responses=AssetPriceRangePointSerializer(many=True),
    )
    def get(self, request: Request, code: str | None = None) -> Response:
        """Return all saved observations within the inclusive requested range."""
        if code is None:
            code = request.query_params.get("code")
        asset = get_object_or_404(Asset, code=code)
        query_data = {
            "from_date": request.query_params.get("from"),
            "to_date": request.query_params.get("to"),
        }
        if "kind" in request.query_params:
            query_data["kind"] = request.query_params.get("kind")
        query = AssetPriceRangeQuerySerializer(data=query_data)
        query.is_valid(raise_exception=True)
        values = query.validated_data
        observations = asset.prices.filter(
            kind=values["kind"], date__range=(values["from_date"], values["to_date"])
        ).order_by("date")
        return Response(AssetPriceRangePointSerializer(observations, many=True).data)


@extend_schema_view(get=extend_schema(parameters=[OpenApiParameter("code", str, required=True)]))
class AssetPriceRangeByCodeView(AssetPriceRangeView):
    """Query-string lookup for catalog codes that cannot safely occupy a URL path."""


class SyncPricesView(AssetDetailView):
    """手动触发价格与汇率同步。

    POST /api/portfolio/assets/sync/  返回同步结果与成功 / 失败清单
    """

    @extend_schema(responses=AssetDetailSerializer)
    def get(self, request: Request, code: str | None = "sync") -> Response:
        """The catalog may contain an asset named sync at this same URL."""
        return super().get(request, code)

    @extend_schema(
        request=None,
        responses={200: SyncPricesResponseSerializer},
        description=(
            "手动触发持仓资产的最新价格与外币汇率同步。"
            "返回两个数据源的同步结果（成功/失败计数与失败清单），以及同步截止时间 as_of。"
        ),
    )
    def post(self, request: Request) -> Response:
        """拉取当前账本需要的行情并记录各源结果。"""
        return Response(sync_quotes(_current_user(request)))


class SummaryView(APIView):
    """总览数字与提示位。

    GET /api/portfolio/summary/

    市值 / 成本 / 收益全部复用 ``calculate_positions``，与持仓表格共用同一套
    重放实现，避免两处算法各写一遍导致的分位偏差。当日涨跌来自快照差分。
    """

    permission_classes = [permissions.IsAuthenticated]

    @extend_schema(
        responses={200: SummarySerializer},
        description=(
            "返回总览页所需的全部聚合数字：总市值、当日涨跌（来自快照差分）、累计收益、"
            "在途金额、持仓天数、年化收益（现金流样本不足时为空），以及价格/汇率数据新鲜度与缺口计数。"
            "daily_gain_reason 说明当日涨跌为空的原因（缺价 / 缺汇率 / 转移日 / 无前序快照）。"
        ),
    )
    def get(self, request: Request) -> Response:
        """聚合总览数据。"""
        user = _current_user(request)
        as_of = timezone.now()
        today = timezone.localdate(as_of)

        # ---- 持仓聚合：与持仓表格同一套算法 ----
        ledger = load_ledger(user, today)
        held_rows, totals = calculate_positions(
            user, today, group="asset", ledger=ledger, as_of=as_of
        )
        daily_gain, daily_gain_pct, daily_gain_reason = current_return(user, ledger, totals)
        total_gain = totals.holding_gain + totals.realized_gain
        total_gain_pct = percentage(totals.gain_since_open, totals.invested_cost)
        in_transit = ledger.in_transit.quantize(CENT)
        annualized = ledger_return(ledger, held_rows)
        held_assets = {row.asset_id for row in held_rows}
        first_buy = min(
            (
                min(event.day, event.order.trade_date)
                for event in ledger.settlements
                if event.order.asset_id in held_assets
                and event.order.type in {"opening_balance", "buy"}
            ),
            default=today,
        )
        holding_days = (today - first_buy).days
        price_as_of = max((r.price_date for r in held_rows if r.price_date), default=None)
        fx_as_of = max(
            (r.valuation_fx_date for r in held_rows if r.valuation_fx_date), default=None
        )

        calendar = Calendar()
        calendar.is_open("CN", today)
        return Response(
            {
                "calendar_expired": calendar.expired or totals.calendar_expired,
                "total_market_value": str(totals.market_value),
                "daily_gain": daily_gain,
                "daily_gain_pct": daily_gain_pct,
                "daily_gain_reason": daily_gain_reason,
                "total_gain": str(total_gain),
                "total_gain_pct": str(total_gain_pct) if total_gain_pct is not None else None,
                "cost_basis": str(totals.remaining_cost),
                "in_transit": str(in_transit),
                "holding_days": holding_days,
                "annualized_return": str(annualized) if annualized is not None else None,
                "price_as_of": price_as_of,
                "fx_as_of": fx_as_of,
                "price_missing": len({r.asset_id for r in held_rows if r.latest_price is None}),
                "fx_missing": len({r.asset_id for r in held_rows if r.valuation_fx_rate is None}),
            }
        )


ORDERING_FIELDS = {
    "asset_name",
    "shares",
    "market_value",
    "holding_gain",
    "holding_gain_pct",
    "channel_name",
}
DEFAULT_ORDERING = "-market_value"


def _parse_ordering(raw: str | None) -> tuple[str, bool]:
    """解析排序参数，返回 (sort_key, reverse)。"""
    if not raw:
        raw = DEFAULT_ORDERING
    field = raw.removeprefix("-")
    if field not in ORDERING_FIELDS:
        return "market_value", True
    return field, raw.startswith("-")


def _ordered[T](items: list[T], key: Callable[[T], Any], reverse: bool) -> list[T]:
    """Keep unavailable values last in both directions; retain tiebreak order."""
    known = [item for item in items if key(item) is not None]
    return sorted(known, key=key, reverse=reverse) + [item for item in items if key(item) is None]


class PositionPagination(PageNumberPagination):
    """持仓分页：响应体追加 ``totals``。

    注意 totals 已经在上层算好了，这里只负责把序列化结果挂到响应里。
    """

    page_size = 20
    page_size_query_param = "page_size"
    max_page_size = 100

    def __init__(self, totals: PositionTotals | None = None) -> None:
        """存储 totals，供 ``get_paginated_response`` 注入响应。"""
        super().__init__()
        self._totals = totals

    def get_page_size(self, request: Request) -> int | None:
        """One channel, with all its children, always occupies one channel page."""
        if request.query_params.get("group") == "channel":
            return 1
        return super().get_page_size(request)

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
            OpenApiParameter(name="page", description="页码，从 1 开始", type=int),
            OpenApiParameter(name="page_size", description="资产模式每页行数，最多 100", type=int),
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
        as_of = timezone.now()
        today = timezone.localdate(as_of)

        include_zero = request.query_params.get("include_zero", "").lower() in {"1", "true"}
        group = "channel" if request.query_params.get("group") == "channel" else "asset"
        ledger = load_ledger(user, today)
        rows, totals = calculate_positions(
            user, today, include_zero=True, group=group, ledger=ledger, as_of=as_of
        )
        field, reverse = _parse_ordering(request.query_params.get("ordering"))
        # Stable tie-breakers keep equally valued positions on the same page across requests.
        rows.sort(key=lambda row: (row.asset_code, row.venue, row.channel_id or 0))
        rows = _ordered(rows, lambda row: getattr(row, field), reverse)
        paginator = PositionPagination(totals=totals)
        if group == "channel":
            response = self._channels(request, paginator, rows, include_zero, field, reverse)
        else:
            visible = [row for row in rows if include_zero or row.shares > 0]
            page = paginator.paginate_queryset(visible, request)
            response = paginator.get_paginated_response(
                list(PositionSerializer(page, many=True).data)
            )
        if not response.data["count"]:
            if rows:
                reason = "closed_hidden"
            elif ledger.in_transit:
                reason = "in_transit"
            elif Transaction.objects.filter(user=user).exists():
                reason = "no_settled_shares"
            elif Channel.objects.filter(user=user, is_archived=False).exists():
                reason = "no_transactions"
            else:
                reason = "no_active_channel"
            response.data["empty_reason"] = reason
        return response

    @staticmethod
    def _channels(  # noqa: PLR0913, PLR0917
        request: Request,
        paginator: PositionPagination,
        rows: list[PositionRow],
        include_zero: bool,
        field: str,
        reverse: bool,
    ) -> Response:
        """Page whole channels and return the subtotals alongside their flat position rows."""
        channels: dict[int | None, list[PositionRow]] = {}
        for row in rows:
            channels.setdefault(row.channel_id, []).append(row)
        subtotals = {key: position_totals(items) for key, items in channels.items()}
        ids = [key for key in channels if include_zero or subtotals[key].count]
        ids.sort(key=lambda key: (channels[key][0].channel_name or "", key))
        if field in {"market_value", "holding_gain", "holding_gain_pct"}:
            ids = _ordered(ids, lambda key: getattr(subtotals[key], field), reverse)
        elif field == "channel_name":
            ids.sort(key=lambda key: channels[key][0].channel_name or "", reverse=reverse)
        page = paginator.paginate_queryset(ids, request) or []
        selected = [r for key in page for r in channels[key] if include_zero or r.shares > 0]
        response = paginator.get_paginated_response(
            list(PositionSerializer(selected, many=True).data)
        )
        response.data["channel_groups"] = [
            {
                "channel_id": key,
                "channel_name": channels[key][0].channel_name,
                "subtotal": PositionTotalsSerializer(subtotals[key]).data,
            }
            for key in page
        ]
        return response


class SnapshotRecalculateView(APIView):
    """按当前账本和用户确认的日期区间重新结算。"""

    permission_classes = [permissions.IsAuthenticated]

    @extend_schema(request=SnapshotRangeSerializer, responses=RecalculateResultSerializer)
    def post(self, request: Request) -> Response:
        """覆盖已有快照，补齐缺失日期，并按日返回结果。"""
        interval = SnapshotRangeSerializer(data=request.data)
        interval.is_valid(raise_exception=True)
        dates = interval.validated_data
        result = recalculate_range(_current_user(request), dates["from_date"], dates["to_date"])
        return Response(RecalculateResultSerializer(result).data)


class SnapshotListView(generics.ListAPIView[DailySnapshot]):
    """Return only stored daily results, including incomplete valuations, in chronological order."""

    permission_classes = [permissions.IsAuthenticated]
    serializer_class = SnapshotSerializer
    pagination_class = None

    @extend_schema(parameters=[OpenApiParameter("from", date), OpenApiParameter("to", date)])
    def get(self, request: Request, *args: Any, **kwargs: Any) -> Response:
        """Read a closed date interval without recalculating data."""
        return super().get(request, *args, **kwargs)

    def get_queryset(self) -> models.QuerySet[DailySnapshot, DailySnapshot]:
        """Validate optional inclusive bounds and restrict the series to the authenticated user."""
        days = {}
        for name in ("from", "to"):
            raw = self.request.query_params.get(name)
            if raw is not None:
                try:
                    days[name] = date.fromisoformat(raw)
                except ValueError as exc:
                    raise ValidationError({name: "请填写有效日期 YYYY-MM-DD"}) from exc
        if "from" in days and "to" in days and days["from"] > days["to"]:
            raise ValidationError({"to": "结束日期不能早于开始日期"})
        qs = DailySnapshot.objects.filter(user=_current_user(self.request)).order_by("date")
        if "from" in days:
            qs = qs.filter(date__gte=days["from"])
        if "to" in days:
            qs = qs.filter(date__lte=days["to"])
        return qs


class LedgerPagination(PageNumberPagination):
    """账本流水、定投页和补记入口共用的分页上限。"""

    page_size_query_param = "page_size"
    max_page_size = 100


class SIPPlanPagination(LedgerPagination):
    """在定投分页契约中声明整个筛选结果的状态。"""

    def get_page_number(self, request: Request, paginator: "Paginator[PlanRow]") -> int | str:
        """Find a saved card only within the owner's already filtered and sorted result."""
        locate = request.query_params.get("locate")
        if locate is not None:
            target = serializers.IntegerField(min_value=1).run_validation(locate)
            if self.page_query_param in request.query_params:
                return super().get_page_number(request, paginator)
            for index, row in enumerate(paginator.object_list):
                if row.plan.pk == target:
                    return 1 + index // paginator.per_page
        return super().get_page_number(request, paginator)

    def get_paginated_response(self, data: Any) -> Response:
        """Return the located page and ordinary links for subsequent browsing."""
        response = super().get_paginated_response(data)
        assert self.request is not None and self.page is not None
        if "locate" in self.request.query_params:
            response.data["page"] = self.page.number
            for key in ("next", "previous"):
                if link := response.data[key]:
                    response.data[key] = remove_query_param(link, "locate")
        return response

    def get_paginated_response_schema(self, schema: dict[str, Any]) -> dict[str, Any]:
        """描述分页前的全量计划状态和到期未确认计划数。"""
        result = super().get_paginated_response_schema(schema)
        result["properties"]["page"] = {"type": "integer", "description": "定位卡片时的页码"}
        result["required"].extend(("all_ended", "due_plan_count", "calendar_expired"))
        result["properties"]["calendar_expired"] = {
            "type": "boolean",
            "description": "上海当前业务日的中国交易日历是否降级为工作日判断。",
        }
        result["properties"]["due_plan_count"] = {
            "type": "integer",
            "minimum": 0,
            "description": "当前账本匹配筛选条件且有到期未确认交易的计划数。",
        }
        result["properties"]["all_ended"] = {
            "type": "boolean",
            "description": "当前账本中匹配筛选条件的计划非空且全部已结束。",
        }
        return result


class SIPPlanListView(generics.ListAPIView[Any]):
    """定投计划列表，包括可补记历史扣款的已暂停和已结束计划。"""

    permission_classes = [permissions.IsAuthenticated]
    serializer_class = SIPPlanSerializer
    pagination_class = SIPPlanPagination

    def get_queryset(self) -> models.QuerySet[SIPPlan]:
        """先按当前用户、资产和渠道限制计划，再批量取得相关公告和扣款。"""
        user = _current_user(self.request)
        plans = sip_plan_rows(user)
        filters = SIPPlanFilterSerializer(data=self.request.query_params)
        filters.is_valid(raise_exception=True)
        if code := filters.validated_data.get("asset_code"):
            plans = plans.filter(asset__code=code)
        if channel := filters.validated_data.get("channel_id"):
            plans = plans.filter(channel_id=channel)
        if key := filters.validated_data.get("create_request_id"):
            plans = plans.filter(create_request_id=key)
        return plans

    @extend_schema(
        parameters=[
            SIPPlanFilterSerializer,
            OpenApiParameter("locate", int, description="定位计划所在页"),
        ]
    )
    def list(self, request: Request, *args: Any, **kwargs: Any) -> Response:
        """对全部匹配计划按状态、实际下次扣款日和 ID 稳定排序后分页。"""
        today = timezone.localdate(timezone=SHANGHAI)
        rows = [PlanRow.from_plan(plan, today) for plan in self.get_queryset()]
        status_order = {status: i for i, status in enumerate(SIPPlan.Status.values)}
        rows.sort(
            key=lambda row: (
                status_order[row.plan.status],
                row.next_deduction_date is None,
                row.next_deduction_date,
                row.plan.pk,
            )
        )
        page = self.paginate_queryset(rows)
        response = self.get_paginated_response(self.get_serializer(page, many=True).data)
        response.data["all_ended"] = bool(rows) and all(
            row.plan.status == SIPPlan.Status.ENDED for row in rows
        )
        response.data["due_plan_count"] = sum(row.history.due_unconfirmed > 0 for row in rows)
        response.data["calendar_expired"] = is_trading_day("CN", today, with_status=True).expired
        return response

    @extend_schema(
        request=SIPCreateSerializer,
        parameters=[OpenApiParameter("Idempotency-Key", str, OpenApiParameter.HEADER)],
        responses={201: SIPPlanSerializer, 200: SIPPlanSerializer},
    )
    @transaction.atomic
    def post(self, request: Request) -> Response:
        """Create one plan per submitted intent, including when the response was lost."""
        user = lock_book(_current_user(request).pk)
        inputs = SIPCreateSerializer(data=request.data)
        inputs.is_valid(raise_exception=True)
        fields = dict(inputs.validated_data)
        key = None
        signature = ""
        if "Idempotency-Key" in request.headers:
            key = serializers.UUIDField().run_validation(request.headers["Idempotency-Key"])
            signature = fingerprint(fields)
            prior = SIPPlan.objects.filter(user=user, create_request_id=key).first()
            if prior:
                if prior.create_fingerprint != signature:
                    raise LedgerConflict("该次新建请求已经保存，请重新核对计划")
                return sip_plan_response(user, prior.pk)
        asset = Asset.objects.select_for_update().filter(code=fields.pop("asset_code")).first()
        if asset is None or asset.status == Asset.Status.LIQUIDATED:
            raise ValidationError({"asset_code": "请选择尚未清盘的资产"})
        channel = Channel.objects.filter(
            pk=fields.pop("channel_id"), user=user, is_archived=False
        ).first()
        if channel is None:
            raise ValidationError({"channel_id": "请选择当前账本中未归档的渠道"})
        plan = SIPPlan.objects.create(
            user=user,
            asset=asset,
            channel=channel,
            create_request_id=key,
            create_fingerprint=signature,
            **fields,
        )
        return sip_plan_response(user, plan.pk, status.HTTP_201_CREATED)


def sip_plan_response(user: User, pk: int, code: int = status.HTTP_200_OK) -> Response:
    """Re-read database-tracked terms and calculate the same card as the refreshed list."""
    plan = get_object_or_404(sip_plan_rows(user), pk=pk)
    return Response(
        SIPPlanSerializer(PlanRow.from_plan(plan, timezone.localdate(timezone=SHANGHAI))).data,
        status=code,
    )


def set_sip_status(plan: SIPPlan, target: str) -> None:
    """Apply a status-only PATCH to the locked, nonterminal plan."""
    fields = ["status", "updated_at"]
    if target == SIPPlan.Status.ACTIVE:
        today = timezone.localdate(timezone=SHANGHAI)
        if plan.end_type == SIPPlan.EndType.BY_DATE and plan.end_date and plan.end_date < today:
            raise ValidationError({"detail": "已过计划截止日，无法恢复"})
        if confirmed_target_reached(plan):
            raise ValidationError({"detail": "已确认期数达到目标，无法恢复"})
        plan.last_resumed_on = today
        fields.append("last_resumed_on")
    plan.status = target
    plan.save(update_fields=fields)


class SIPPlanUpdateView(APIView):
    """Change future plan terms while preserving its identity and existing deductions."""

    permission_classes = [permissions.IsAuthenticated]

    @extend_schema(
        request=SIPUpdateSerializer,
        parameters=[OpenApiParameter("X-SIP-Plan-Version", str, OpenApiParameter.HEADER)],
        responses={200: SIPPlanSerializer},
    )
    @transaction.atomic
    def patch(self, request: Request, pk: int) -> Response:
        """Validate and apply a partial edit against the locked plan and current ledger."""
        user = lock_book(_current_user(request).pk)
        plan = get_object_or_404(
            SIPPlan.objects.select_for_update(of=("self",)), pk=pk, user=user, channel__user=user
        )
        if isinstance(request.data, Mapping) and "status" in request.data:
            if plan.status == SIPPlan.Status.ENDED:
                raise ValidationError({"detail": "计划已结束，无法变更状态"})
            if request.data.keys() == {"status"} and request.data["status"] == plan.status:
                # A lost receipt may be replayed with the originally reviewed version.
                return sip_plan_response(user, pk)
        if "X-SIP-Plan-Version" in request.headers:
            reviewed = serializers.DateTimeField().run_validation(
                request.headers["X-SIP-Plan-Version"]
            )
            if reviewed != plan.updated_at:
                raise LedgerConflict("计划已更新，请重新核对当前计划")
        if plan.status == SIPPlan.Status.ENDED:
            raise ValidationError({"detail": "已结束的计划不能修改"})
        inputs = SIPUpdateSerializer(plan, data=request.data, partial=True)
        inputs.is_valid(raise_exception=True)
        if "status" in inputs.validated_data:
            set_sip_status(plan, inputs.validated_data["status"])
            return sip_plan_response(user, pk)
        changes = {k: v for k, v in inputs.validated_data.items() if getattr(plan, k) != v}
        if changes:
            target_changed = bool({"end_type", "end_count"} & changes.keys())
            if target_changed:
                adopt_legacy_slots(plan)
            for field, value in changes.items():
                setattr(plan, field, value)
            if target_changed and confirmed_target_reached(plan):
                plan.status = SIPPlan.Status.ENDED
                changes["status"] = plan.status
            plan.save(update_fields=[*changes, "updated_at"])
        return sip_plan_response(user, pk)


class TransactionPagination(LedgerPagination):
    """Show five pending applications by default while keeping ordinary ledger pages intact."""

    page_size_query_description = "每页条数，待确认默认 5 条，其他查询默认 20 条，上限 100 条。"

    def get_page_size(self, request: Request) -> int | None:
        """Explicit sizes use the shared ledger limit, including on filtered pending pages."""
        self.page_size = (
            5
            if request.query_params.get("status") == Transaction.Status.PENDING
            else LedgerPagination.page_size
        )
        return super().get_page_size(request)


class TransactionListView(TransactionCreateView, generics.ListAPIView[Transaction]):
    """Browse the current owner's ledger or post one new entry on the same collection."""

    serializer_class = TransactionListRowSerializer
    pagination_class = TransactionPagination

    @extend_schema(
        parameters=[TransactionFilters], responses=TransactionListRowSerializer(many=True)
    )
    def get(self, request: Request, *args: Any, **kwargs: Any) -> Response:
        """Return standard DRF pagination for all statuses, including failed and voided."""
        return self.list(request, *args, **kwargs)

    def get_queryset(self) -> models.QuerySet[Transaction]:
        """Apply validated filters before counting and fetching the current page."""
        form = TransactionFilters(data=self.request.query_params)
        form.is_valid(raise_exception=True)
        params: dict[str, Any] = dict(form.validated_data)
        return transaction_rows(_current_user(self.request), **params)
