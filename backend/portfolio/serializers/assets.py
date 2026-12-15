"""Asset catalog, price history and synchronization responses."""

from __future__ import annotations

from typing import Any

from rest_framework import serializers

from portfolio.models import Asset, AssetPrice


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


class SyncPricesResponseSerializer(serializers.Serializer[Any]):
    """手工同步价格的响应结构。"""

    price = serializers.DictField()
    fx = serializers.DictField()
    as_of = serializers.DateTimeField()
