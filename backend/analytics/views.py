"""仅展示当前账号已经结算的历史收益。"""

from django.utils import timezone
from drf_spectacular.utils import extend_schema
from rest_framework import permissions
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.views import APIView

from analytics.serializers import PerformanceQuerySerializer, PerformanceSerializer
from analytics.services import performance
from core.api import EXPECTED_USER_HEADER, SameSessionUser, current_user
from market_data.calendar import SHANGHAI


class PerformanceView(APIView):
    """累计收益与月度统计，缺少估值或日收益时标记缺口。"""

    permission_classes = [permissions.IsAuthenticated, SameSessionUser]

    @extend_schema(
        parameters=[EXPECTED_USER_HEADER, PerformanceQuerySerializer],
        responses=PerformanceSerializer,
    )
    def get(self, request: Request) -> Response:
        """默认返回全部日结历史，支持最近 30、90 或 365 天。"""
        params = PerformanceQuerySerializer(data=request.query_params)
        params.is_valid(raise_exception=True)
        result = performance(
            current_user(request),
            params.validated_data["range"],
            today=timezone.localdate(timezone=SHANGHAI),
        )
        return Response(PerformanceSerializer(result).data, headers={"Cache-Control": "no-store"})
