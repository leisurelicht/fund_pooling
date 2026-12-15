"""账本的数据源开关与最近一次行情同步状态。"""

from collections.abc import Mapping
from typing import Any

from rest_framework import serializers

from portfolio.models import UserSettings
from portfolio.quotes.sync import Failure


class SettingsUpdateSerializer(serializers.Serializer[UserSettings]):
    """只能提交一个或两个开关，状态和时间由同步任务维护。"""

    price_sync_enabled = serializers.BooleanField(required=False)
    fx_sync_enabled = serializers.BooleanField(required=False)

    def to_internal_value(self, data: Any) -> dict[str, Any]:
        """拒绝空请求和隐式类型转换，避免把缺省开关当作关闭。"""
        if not isinstance(data, Mapping) or not data:
            raise serializers.ValidationError({"detail": "请至少提交一个同步开关"})
        if unknown := data.keys() - self.fields.keys():
            raise serializers.ValidationError(dict.fromkeys(unknown, "不允许写入此字段"))
        if invalid := [name for name, value in data.items() if not isinstance(value, bool)]:
            raise serializers.ValidationError(dict.fromkeys(invalid, "同步开关必须是布尔值"))
        return super().to_internal_value(data)


class UserSettingsSerializer(serializers.ModelSerializer[UserSettings]):
    """首次读取和同步后都返回同一结构。"""

    last_sync_failures = serializers.SerializerMethodField()

    class Meta:
        """只公开当前用户的数据源设置和同步状态。"""

        model = UserSettings
        fields = (
            "price_sync_enabled",
            "fx_sync_enabled",
            "price_synced_at",
            "fx_synced_at",
            "last_sync_failures",
        )
        read_only_fields = fields

    def get_last_sync_failures(self, obj: UserSettings) -> list[Failure]:
        """从未同步时数据库中的空值对外也表示没有失败项。"""
        return obj.last_sync_failures or []
