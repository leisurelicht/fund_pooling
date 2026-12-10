"""持仓管理的 DRF 序列化器。"""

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
    """渠道序列化器，按行显示用户字段。"""

    class Meta:
        """渠道全字段序列化。"""

        model = Channel
        fields = ["id", "name", "type", "is_default", "is_archived"]
        read_only_fields = ["is_default", "is_archived"]
