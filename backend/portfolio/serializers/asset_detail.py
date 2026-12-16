"""Read models for a single asset's shared prices and the current owner's ledger."""

from typing import Any

from rest_framework import serializers

from market_data.serializers.assets import AssetSerializer, PriceSerializer
from portfolio.serializers import (
    TWO_DECIMAL_PERCENT_PATTERN,
    PositionSerializer,
    TransactionRowSerializer,
)
from portfolio.transactions.queries import TransactionListRowSerializer


class RecentTransactionSerializer(TransactionListRowSerializer):
    """Show the same settlement amounts, units and partial outcomes as the ledger."""

    class Meta(TransactionListRowSerializer.Meta):
        """Exclude list-specific actions and the additional transfer-cost replay."""

        fields = [
            *TransactionRowSerializer.Meta.fields,
            "confirmed_shares",
            "remaining_shares",
            "cancelled_shares",
            "refund_amount",
        ]


class AssetPriceGroupsSerializer(serializers.Serializer[Any]):
    """The last thirty calendar days of actual observations, newest first in each group."""

    nav = PriceSerializer(many=True)
    close = PriceSerializer(many=True)
    iopv = PriceSerializer(many=True)


class AssetTotalsSerializer(serializers.Serializer[Any]):
    """Combine channel balances before rounding, retaining gaps in the valuation."""

    shares = serializers.DecimalField(max_digits=24, decimal_places=4)
    remaining_cost = serializers.DecimalField(max_digits=20, decimal_places=2, allow_null=True)
    market_value = serializers.DecimalField(max_digits=20, decimal_places=2, allow_null=True)
    holding_gain = serializers.DecimalField(max_digits=20, decimal_places=2, allow_null=True)
    holding_gain_pct = serializers.RegexField(TWO_DECIMAL_PERCENT_PATTERN, allow_null=True)
    total_gain = serializers.DecimalField(max_digits=21, decimal_places=2, allow_null=True)
    cumulative_gain_pct = serializers.RegexField(TWO_DECIMAL_PERCENT_PATTERN, allow_null=True)
    missing_price = serializers.IntegerField(min_value=0)
    missing_fx = serializers.IntegerField(min_value=0)


class AssetDetailSerializer(serializers.Serializer[dict[str, Any]]):
    """Asset catalog fields plus this owner's positions, investor return and recent entries."""

    prices = AssetPriceGroupsSerializer()
    holdings = PositionSerializer(many=True, allow_null=True)
    totals = AssetTotalsSerializer(allow_null=True)
    recent_transactions = RecentTransactionSerializer(many=True)
    annualized_return = serializers.RegexField(r"^-?[0-9]+\.[0-9]{4}$", allow_null=True)

    def get_fields(self) -> dict[str, serializers.Field[Any, Any, Any, Any]]:
        """Use the same flat public asset fields as the catalog."""
        return {**AssetSerializer().get_fields(), **super().get_fields()}


class SyncPricesResponseSerializer(serializers.Serializer[Any]):
    """手工同步价格的响应结构。"""

    price = serializers.DictField()
    fx = serializers.DictField()
    as_of = serializers.DateTimeField()
