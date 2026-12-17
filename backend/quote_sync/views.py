"""账本行情同步及只读任务状态。"""

from drf_spectacular.utils import extend_schema
from rest_framework import permissions
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.views import APIView

from core.api import EXPECTED_USER_HEADER, SameSessionUser, current_user
from quote_sync.models import QuoteSyncState
from quote_sync.serializers import QuoteSyncResultSerializer, QuoteSyncStateSerializer
from quote_sync.services import sync_quotes


class QuoteSyncStatusView(APIView):
    """查询本人的同步结果，不触发同步或创建记录。"""

    permission_classes = [permissions.IsAuthenticated, SameSessionUser]

    @extend_schema(parameters=[EXPECTED_USER_HEADER], responses=QuoteSyncStateSerializer)
    def get(self, request: Request) -> Response:
        """从未同步时返回空时间和空列表。"""
        user = current_user(request)
        state = QuoteSyncState.objects.filter(user=user).first() or QuoteSyncState(user=user)
        return Response(QuoteSyncStateSerializer(state).data, headers={"Cache-Control": "no-store"})


class QuoteSyncView(APIView):
    """手动触发当前账号已启用的价格与汇率同步。"""

    permission_classes = [permissions.IsAuthenticated, SameSessionUser]

    @extend_schema(
        request=None,
        parameters=[EXPECTED_USER_HEADER],
        responses={200: QuoteSyncResultSerializer},
        description=(
            "按持仓、定投和快照缺口同步已启用的价格与汇率。"
            "返回本次价格、汇率统计和截止时间。两类失败明细可从状态接口读取。"
        ),
    )
    def post(self, request: Request) -> Response:
        """拉取当前账本需要的行情并记录各源结果。"""
        return Response(sync_quotes(current_user(request)), headers={"Cache-Control": "no-store"})
