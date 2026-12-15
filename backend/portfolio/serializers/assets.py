"""Asset catalog, price history and synchronization responses."""

from __future__ import annotations

from typing import Any

from rest_framework import serializers

from portfolio.models import Asset, AssetPrice

from .common import SnapshotRangeDateField


class AssetSerializer(serializers.ModelSerializer[Asset]):
    """资产字典的序列化器。"""

    class Meta:
        """资产全字段序列化。"""

        model = Asset
        fields = [
            "code",
            "name",
            "type",
            "currency",
            "market",
            "is_listed",
            "manager",
            "risk_level",
            "status",
        ]
        read_only_fields = ["status"]
        # The create endpoint resolves competing inserts against the unique database key.
        extra_kwargs: dict[str, Any] = {"code": {"validators": []}}


class PriceSerializer(serializers.ModelSerializer[AssetPrice]):
    """One dated price in the asset's own currency."""

    class Meta:
        """Price history fields."""

        model = AssetPrice
        fields = ["date", "price", "kind", "source"]


class PricePointSerializer(PriceSerializer):
    """The selected series determines the kind for all observations."""

    class Meta(PriceSerializer.Meta):
        """Expose only the date, original currency price and provenance."""

        fields = ["date", "price", "source"]


class AssetPriceRangeSerializer(serializers.Serializer[Any]):
    """One NAV or close series, with inclusive ISO calendar bounds."""

    kind = serializers.ChoiceField(choices=["nav", "close"], default="nav")

    def get_fields(self) -> dict[str, serializers.Field[Any, Any, Any, Any]]:
        """Use the public query name 'from', a reserved Python keyword."""
        return {
            **super().get_fields(),
            "from": SnapshotRangeDateField(),
            "to": SnapshotRangeDateField(),
        }

    def validate(self, attrs: dict[str, Any]) -> dict[str, Any]:
        """Historical chart ranges have no pagination or recalculation length limit."""
        if attrs["from"] > attrs["to"]:
            raise serializers.ValidationError({"to": "结束日期不能早于开始日期"})
        return attrs


class SyncPricesResponseSerializer(serializers.Serializer[Any]):
    """手工同步价格的响应结构。"""

    price = serializers.DictField()
    fx = serializers.DictField()
    as_of = serializers.DateTimeField()
