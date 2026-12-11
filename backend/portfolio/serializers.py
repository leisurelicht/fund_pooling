"""持仓管理的 DRF 序列化器。"""

from typing import Any

from rest_framework import serializers

from portfolio.models import Asset, Channel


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


class ChannelSerializer(serializers.ModelSerializer[Channel]):
    """渠道的列表与详情字段。

    ``is_default`` / ``is_archived`` 保持可写，否则 PATCH 无法改默认或归档；
    两者的一致性（默认必须指向未归档渠道）由 ``validate`` 与视图的顺延逻辑共同保证。
    """

    class Meta:
        """渠道全字段序列化（id 由 DRF 自动只读）。"""

        model = Channel
        fields = ["id", "name", "type", "is_default", "is_archived"]

    def validate(self, attrs: dict[str, Any]) -> dict[str, Any]:
        """拒绝「归档 + 默认」组合，以及直接取消默认（会让用户没有默认渠道）。"""
        instance = self.instance
        is_archived = attrs.get("is_archived", instance.is_archived if instance else False)
        if attrs.get("is_default") is True and is_archived:
            raise serializers.ValidationError(
                {"is_default": "已归档的渠道不能设为默认，请先取消归档"}
            )
        if attrs.get("is_default") is False and instance is not None and instance.is_default:
            raise serializers.ValidationError(
                {"is_default": "默认渠道不能直接取消，请将其他渠道设为默认"}
            )
        return attrs


class SummarySerializer(serializers.Serializer[Any]):
    """总览接口响应结构，供 drf-spectacular 生成 OpenAPI schema。

    本身不参与序列化——SummaryView 手写 dict 返回，只用它声明 schema。
    """

    total_market_value = serializers.DecimalField(max_digits=20, decimal_places=2)
    daily_gain = serializers.DecimalField(max_digits=14, decimal_places=2, allow_null=True)
    daily_gain_pct = serializers.DecimalField(max_digits=8, decimal_places=4, allow_null=True)
    total_gain = serializers.DecimalField(max_digits=20, decimal_places=2)
    total_gain_pct = serializers.DecimalField(max_digits=8, decimal_places=2, allow_null=True)
    cost_basis = serializers.DecimalField(max_digits=20, decimal_places=2)
    in_transit = serializers.DecimalField(max_digits=14, decimal_places=2)
    holding_days = serializers.IntegerField(min_value=0)
    annualized_return = serializers.DecimalField(max_digits=8, decimal_places=4, allow_null=True)
    price_as_of = serializers.DateField(allow_null=True)
    fx_as_of = serializers.DateField(allow_null=True)
    price_missing = serializers.IntegerField(min_value=0)
    fx_missing = serializers.IntegerField(min_value=0)
