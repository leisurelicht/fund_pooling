"""账本行情同步及只读任务状态。"""

from drf_spectacular.utils import extend_schema
from rest_framework import permissions
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.views import APIView

from core.api import EXPECTED_USER_HEADER, SameSessionUser, current_user
from portfolio.models import QuoteSyncState
from portfolio.quotes.sync import sync_quotes
from portfolio.serializers.asset_detail import AssetDetailSerializer
from portfolio.serializers.sync import QuoteSyncStateSerializer, SyncPricesResponseSerializer
from portfolio.views.assets import AssetDetailView


class QuoteSyncStatusView(APIView):
    """查询本人的同步结果，不触发同步或创建记录。"""

    permission_classes = [permissions.IsAuthenticated, SameSessionUser]

    @extend_schema(parameters=[EXPECTED_USER_HEADER], responses=QuoteSyncStateSerializer)
    def get(self, request: Request) -> Response:
        """从未同步时返回空时间和空列表。"""
        state = (
            QuoteSyncState.objects.filter(user=current_user(request)).first() or QuoteSyncState()
        )
        return Response(QuoteSyncStateSerializer(state).data, headers={"Cache-Control": "no-store"})


class SyncPricesView(AssetDetailView):
    """手动触发价格与汇率同步。

    POST /api/portfolio/assets/sync/  返回同步结果与成功 / 失败清单
    """

    permission_classes = [permissions.IsAuthenticated, SameSessionUser]

    @extend_schema(responses=AssetDetailSerializer)
    def get(self, request: Request, code: str | None = "sync") -> Response:
        """The catalog may contain an asset named sync at this same URL."""
        return super().get(request, code)

    @extend_schema(
        request=None,
        parameters=[EXPECTED_USER_HEADER],
        responses={200: SyncPricesResponseSerializer},
        description=(
            "手动触发持仓资产的最新价格与外币汇率同步。"
            "返回两个数据源的同步结果（成功/失败计数与失败清单），以及同步截止时间 as_of。"
        ),
    )
    def post(self, request: Request) -> Response:
        """拉取当前账本需要的行情并记录各源结果。"""
        return Response(sync_quotes(current_user(request)))
