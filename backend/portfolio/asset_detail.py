"""Read models for a single asset's shared prices and the current owner's ledger."""

from decimal import Decimal
from typing import Any

from rest_framework import serializers

from portfolio.serializers import (
    AssetSerializer,
    PositionSerializer,
    PriceSerializer,
    TransactionRowSerializer,
)
from portfolio.transaction_list import TransactionListRowSerializer


class RecentTransactionSerializer(TransactionListRowSerializer):
    """Keep the detail row's original fields and use the ledger's settled amounts and NAV."""

    class Meta(TransactionListRowSerializer.Meta):
        """Exclude list-specific actions and the additional transfer-cost replay."""

        fields = TransactionRowSerializer.Meta.fields


class AssetPriceGroupsSerializer(serializers.Serializer[Any]):
    """The last thirty calendar days of actual observations, newest first in each group."""

    nav = PriceSerializer(many=True)
    close = PriceSerializer(many=True)
    iopv = PriceSerializer(many=True)


class PlainDecimalStringField(serializers.CharField):
    """Serialize exact Decimal values without scientific notation or rounding."""

    def to_representation(self, value: Decimal) -> str:
        """Keep the complete coefficient in a JSON-friendly fixed-point string."""
        return format(value, "f")


class AssetDetailHoldingSerializer(PositionSerializer):
    """Add unrounded bases needed to combine returns across channels and venues."""

    invested_cost = PlainDecimalStringField(
        help_text="累计投入成本（CNY，未舍入；用于跨持仓合并累计收益率）"
    )
    gain_since_open = PlainDecimalStringField(
        help_text="自建账起累计收益（CNY，未舍入；不含初始持仓历史已实现收益）"
    )
    remaining_cost_unrounded = PlainDecimalStringField(
        help_text="剩余持仓成本（CNY，未舍入）"
    )
    market_value_unrounded = PlainDecimalStringField(
        allow_null=True,
        help_text="持仓市值（CNY，未舍入）；缺少价格或汇率时为空",
    )
    holding_gain_unrounded = PlainDecimalStringField(
        allow_null=True,
        help_text="持仓收益（CNY，未舍入）；缺少价格或汇率时为空",
    )


class AssetDetailSerializer(serializers.Serializer[dict[str, Any]]):
    """Asset catalog fields plus this owner's positions, investor return and recent entries."""

    prices = AssetPriceGroupsSerializer()
    holdings = AssetDetailHoldingSerializer(many=True, allow_null=True)
    recent_transactions = RecentTransactionSerializer(many=True)
    annualized_return = serializers.RegexField(r"^-?[0-9]+\.[0-9]{4}$", allow_null=True)

    def get_fields(self) -> dict[str, serializers.Field[Any, Any, Any, Any]]:
        """Use the same flat public asset fields as the catalog."""
        return {**AssetSerializer().get_fields(), **super().get_fields()}
