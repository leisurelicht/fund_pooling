"""总览和持仓列表的 HTTP 接口。"""

from django.utils import timezone
from drf_spectacular.utils import OpenApiParameter, extend_schema
from rest_framework import permissions
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.views import APIView

from core.api import EXPECTED_USER_HEADER, SameSessionUser, current_user
from portfolio.pagination import PositionPagination
from portfolio.serializers import PositionPaginatedResponseSerializer, SummarySerializer
from portfolio.services.positions import list_positions
from portfolio.services.summary import portfolio_summary


@extend_schema(parameters=[EXPECTED_USER_HEADER])
class SummaryView(APIView):
    """总览数字与提示位。

    GET /api/portfolio/summary/

    市值、成本和收益与持仓列表共用估值逻辑。当日涨跌来自快照差分。
    """

    permission_classes = [permissions.IsAuthenticated, SameSessionUser]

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
        data = portfolio_summary(current_user(request), timezone.now())
        return Response(SummarySerializer(data).data)


@extend_schema(parameters=[EXPECTED_USER_HEADER])
class PositionListView(APIView):
    """持仓列表（分页、排序、分组）。

    GET /api/portfolio/positions/
    """

    permission_classes = [permissions.IsAuthenticated, SameSessionUser]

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
        """先按资产或完整渠道分组，再对相应的行或组分页。"""
        params = request.query_params
        listing = list_positions(
            current_user(request),
            timezone.now(),
            by_channel=params.get("group") == "channel",
            include_zero=params.get("include_zero", "").lower() in {"1", "true"},
            ordering=params.get("ordering"),
        )
        return PositionPagination().response(request, listing)
