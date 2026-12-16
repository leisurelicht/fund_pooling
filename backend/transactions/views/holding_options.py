"""按交易日展示持仓选项。

这里复用持仓查询的可用份额、估值汇率和排序。写入时以交易重放结果独立校验。
"""

from typing import Any

from drf_spectacular.utils import extend_schema
from rest_framework import permissions, serializers
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.views import APIView

from core.api import current_user
from portfolio.domain.position import calculate_positions
from transactions.serializers import HoldingDateSerializer


class HoldingOptionSerializer(serializers.Serializer[Any]):
    """The exact row and suggested exchange rate used by the entry form."""

    asset_code = serializers.CharField()
    asset_name = serializers.CharField()
    channel_id = serializers.IntegerField()
    channel_name = serializers.CharField()
    venue = serializers.CharField()
    currency = serializers.CharField()
    available_shares = serializers.DecimalField(max_digits=18, decimal_places=4)
    valuation_fx_rate = serializers.DecimalField(max_digits=18, decimal_places=6, allow_null=True)


class HoldingOptionsView(APIView):
    """List positive positions on the selected date, including historically held positions."""

    permission_classes = [permissions.IsAuthenticated]

    @extend_schema(parameters=[HoldingDateSerializer], responses=HoldingOptionSerializer(many=True))
    def get(self, request: Request) -> Response:
        """Return choices only from the authenticated ledger."""
        query = HoldingDateSerializer(data=request.query_params)
        query.is_valid(raise_exception=True)
        rows, _ = calculate_positions(current_user(request), query.validated_data["trade_date"])
        return Response(HoldingOptionSerializer(rows, many=True).data)
