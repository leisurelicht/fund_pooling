"""Account summary and grouped position lists."""

from collections.abc import Callable
from typing import Any

from django.utils import timezone
from drf_spectacular.utils import OpenApiParameter, extend_schema
from rest_framework import permissions
from rest_framework.pagination import PageNumberPagination
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.views import APIView

from channels.models import UserChannel
from core.api import current_user
from portfolio.domain.ledger import CENT, load_ledger
from portfolio.domain.position import (
    PositionRow,
    PositionTotals,
    calculate_positions,
    percentage,
    position_totals,
    sum_asset_amount,
)
from portfolio.domain.returns import ledger_return
from portfolio.domain.snapshots import current_return
from portfolio.domain.valuation import Calendar
from portfolio.models import Transaction
from portfolio.serializers import (
    PositionPaginatedResponseSerializer,
    PositionSerializer,
    PositionTotalsSerializer,
    SummarySerializer,
)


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
        user = current_user(request)
        as_of = timezone.now()
        today = timezone.localdate(as_of)

        # ---- 持仓聚合：与持仓表格同一套算法 ----
        ledger = load_ledger(user, today)
        held_rows, totals = calculate_positions(
            user, today, group="asset", ledger=ledger, as_of=as_of
        )
        # 持仓表的成本小计只覆盖可估值行。总览按成交时的成本统计全部剩余份额。
        cost_basis = sum_asset_amount(held_rows, lambda row: row.remaining_cost)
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
                "cost_basis": str(cost_basis),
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
        user = current_user(request)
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
            elif UserChannel.objects.filter(user=user, is_archived=False).exists():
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
