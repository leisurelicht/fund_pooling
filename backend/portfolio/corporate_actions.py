"""Manual dividends and unit adjustments on a specific user's dated holding."""

from collections import defaultdict
from datetime import date, datetime
from decimal import Decimal
from typing import Any, cast

from django.contrib.auth.models import User
from django.db import transaction
from django.utils import timezone
from drf_spectacular.utils import extend_schema
from rest_framework import permissions, serializers
from rest_framework.exceptions import APIException, ValidationError
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.views import APIView

from portfolio.domain.ledger import ZERO, load_ledger
from portfolio.domain.position import PositionRow, calculate_positions
from portfolio.models import Asset, Transaction
from portfolio.serializers import TransactionRowSerializer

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


class ActionSerializer(HoldingDateSerializer):
    """Require the fields from the selected platform action and its currency."""

    trade_date = serializers.DateField()
    type = serializers.ChoiceField(choices=ACTION_TYPES)
    asset_code = serializers.SlugRelatedField(slug_field="code", queryset=Asset.objects.all())
    channel_id = serializers.IntegerField(min_value=1)
    venue = serializers.ChoiceField(choices=Transaction.Venue.choices)
    amount = serializers.DecimalField(max_digits=18, decimal_places=2, default=ZERO, min_value=ZERO)
    shares = serializers.DecimalField(max_digits=18, decimal_places=4, default=ZERO)
    nav = serializers.DecimalField(max_digits=12, decimal_places=4, required=False, allow_null=True)
    fx_rate = serializers.DecimalField(max_digits=18, decimal_places=6, required=False)
    notes = serializers.CharField(default="", allow_blank=True)
    client_request_id = serializers.UUIDField(required=False)

    def validate(self, attrs: dict[str, Any]) -> dict[str, Any]:
        """Check platform units, dividend amount, price and exchange-rate requirements."""
        kind = attrs["type"]
        if attrs["asset_code"].currency == Asset.Currency.CNY:
            if attrs.get("fx_rate", 1) != 1:
                raise ValidationError({"fx_rate": "人民币成交汇率须为 1"})
            attrs["fx_rate"] = Decimal(1)
        elif attrs.get("fx_rate", ZERO) <= 0:
            raise ValidationError({"fx_rate": "请填写正的成交汇率"})
        if kind == Transaction.Type.SHARE_ADJUSTMENT:
            if attrs["shares"] == 0 or attrs["amount"] != 0:
                raise ValidationError("无现金拆合须填非零份额增量，金额为零")
        elif attrs["amount"] <= 0:
            raise ValidationError({"amount": "请填写正的分红金额"})
        if kind == Transaction.Type.REINVEST_DIVIDEND:
            if attrs["shares"] <= 0 or (attrs.get("nav") or ZERO) <= 0:
                raise ValidationError("红利再投须填写正的再投份额与净值")
        elif attrs.get("nav") is not None:
            raise ValidationError({"nav": "此类型无需净值"})
        if kind == Transaction.Type.CASH_DIVIDEND and attrs["shares"] != 0:
            raise ValidationError({"shares": "现金分红份额须为零"})
        return attrs


class ShareConflict(APIException):
    """A later transaction already needs the shares being removed."""

    status_code = 409


def _check_reduction(user: User, asset: Asset, row: PositionRow, day: date, delta: Decimal) -> None:
    available = row.available_shares + delta
    if available < 0 or row.shares + delta <= 0:
        raise ValidationError({"shares": "合并后须保留正份额，且须保留已被赎回申请占用的份额"})
    # At each later event, apply its settlement and release of reserved units together.
    ledger = load_ledger(user, timezone.localdate(), asset=asset)
    changes: dict[tuple[date, datetime, int], Decimal] = defaultdict(Decimal)
    for event in ledger.settlements:
        tx = event.order
        if event.day > day and (tx.channel_id, tx.venue) == (row.channel_id, row.venue):
            outgoing = tx.type in (Transaction.Type.SELL, Transaction.Type.TRANSFER_OUT)
            units = -abs(event.shares) if outgoing else event.shares
            changes[event.day, event.booked_at, tx.pk] += units
    for when, booked, tx, reserved in ledger.reservations:
        if when > day and (tx.channel_id, tx.venue) == (row.channel_id, row.venue):
            changes[when, booked, tx.pk] -= reserved
    for (when, _, pk), units in sorted(changes.items()):
        available += units
        if available < 0:
            raise ShareConflict(f"{when} 的流水 {pk} 将短缺 {-available} 份")


class CorporateActionCreateView(APIView):
    """Record the three manual holding actions supported by the entry form."""

    permission_classes = [permissions.IsAuthenticated]

    @extend_schema(request=ActionSerializer, responses={201: TransactionRowSerializer})
    @transaction.atomic
    def post(self, request: Request) -> Response:
        """Lock the ledger, resolve the dated holding and write or replay the request."""
        form = ActionSerializer(data=request.data)
        form.is_valid(raise_exception=True)
        data = dict(form.validated_data)
        asset = data.pop("asset_code")
        user = User.objects.select_for_update().get(pk=cast(User, request.user).pk)
        if key := data.get("client_request_id"):
            prior = Transaction.objects.filter(
                user=user, client_request_id=key, type=data["type"]
            ).first()
            if prior:
                return Response(TransactionRowSerializer(prior).data)
        day = data["trade_date"]
        rows, _ = calculate_positions(user, day, ledger=load_ledger(user, day, asset=asset))
        row = next(
            (r for r in rows if (r.channel_id, r.venue) == (data["channel_id"], data["venue"])),
            None,
        )
        if row is None:
            raise ValidationError({"detail": "该日期在所选渠道和场所没有这笔持仓"})
        if data["shares"] < 0:
            _check_reduction(user, asset, row, day, data["shares"])
        order = Transaction.objects.create(
            user=user, asset=asset, status=Transaction.Status.CONFIRMED, **data
        )
        return Response(TransactionRowSerializer(order).data, status=201)
