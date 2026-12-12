"""Manual dividends and unit adjustments on a specific user's dated holding."""

from datetime import date
from typing import Any, cast

from django.contrib.auth.models import User
from django.utils import timezone
from drf_spectacular.utils import extend_schema
from rest_framework import permissions, serializers
from rest_framework.exceptions import ValidationError
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.views import APIView

from portfolio.domain.position import calculate_positions
from portfolio.models import Transaction

ACTION_TYPES = (
    Transaction.Type.CASH_DIVIDEND,
    Transaction.Type.REINVEST_DIVIDEND,
    Transaction.Type.SHARE_ADJUSTMENT,
)


class HoldingDateSerializer(serializers.Serializer[Any]):
    """The entitlement or adjustment date supplied by the platform."""

    trade_date = serializers.DateField(default=timezone.localdate)

    def validate_trade_date(self, value: date) -> date:
        """Only completed business events can be recorded."""
        if value > timezone.localdate():
            raise ValidationError("交易日期不能晚于今天")
        return value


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
        rows, _ = calculate_positions(cast(User, request.user), query.validated_data["trade_date"])
        return Response(HoldingOptionSerializer(rows, many=True).data)
