"""Read models for a single asset's shared prices and the current owner's ledger."""

from typing import Any

from rest_framework import serializers

from portfolio.serializers import (
    AssetSerializer,
    PositionSerializer,
    PriceSerializer,
    TransactionRowSerializer,
)
from portfolio.transactions.queries import TransactionListRowSerializer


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


class AssetDetailSerializer(serializers.Serializer[dict[str, Any]]):
    """Asset catalog fields plus this owner's positions, investor return and recent entries."""

    prices = AssetPriceGroupsSerializer()
    holdings = PositionSerializer(many=True, allow_null=True)
    recent_transactions = RecentTransactionSerializer(many=True)
    annualized_return = serializers.RegexField(r"^-?[0-9]+\.[0-9]{4}$", allow_null=True)

    def get_fields(self) -> dict[str, serializers.Field[Any, Any, Any, Any]]:
        """Use the same flat public asset fields as the catalog."""
        return {**AssetSerializer().get_fields(), **super().get_fields()}
