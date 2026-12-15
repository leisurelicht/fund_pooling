"""Account-specific distribution channels."""

from __future__ import annotations

from typing import Any

from rest_framework import serializers

from portfolio.models import Channel


class ChannelSerializer(serializers.ModelSerializer[Channel]):
    """渠道的列表与详情字段。

    ``is_default`` / ``is_archived`` 保持可写，否则 PATCH 无法改默认或归档；
    两者的一致性（默认必须指向未归档渠道）由 ``validate`` 与视图的顺延逻辑共同保证。
    """

    # 列表和详情由查询注解给出。刚新建的渠道尚无引用。
    is_used = serializers.BooleanField(read_only=True, default=False)

    class Meta:
        """渠道全字段序列化（id 由 DRF 自动只读）。"""

        model = Channel
        fields = ["id", "name", "type", "is_default", "is_archived", "is_used"]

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
