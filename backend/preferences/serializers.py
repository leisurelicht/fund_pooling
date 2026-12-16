"""账号偏好的读写契约。"""

from collections.abc import Mapping
from typing import Any

from rest_framework import serializers

from preferences.models import Theme, UserPreferences


class PreferencesSerializer(serializers.Serializer[UserPreferences]):
    """按字段提交变更，拒绝隐式布尔转换和未声明的字段。"""

    price_sync_enabled = serializers.BooleanField()
    fx_sync_enabled = serializers.BooleanField()
    theme = serializers.ChoiceField(choices=Theme.choices)
    green_up = serializers.BooleanField()

    def to_internal_value(self, data: Any) -> dict[str, Any]:
        """严格检查原始 JSON，避免错误类型被转换为有效开关。"""
        if not isinstance(data, Mapping) or not data:
            raise serializers.ValidationError({"detail": "请至少提交一项偏好"})
        if unknown := data.keys() - self.fields.keys():
            raise serializers.ValidationError(dict.fromkeys(unknown, "不允许写入此字段"))
        invalid = [
            key
            for key, value in data.items()
            if isinstance(self.fields[key], serializers.BooleanField)
            and not isinstance(value, bool)
        ]
        if invalid:
            raise serializers.ValidationError(dict.fromkeys(invalid, "开关必须是布尔值"))
        return super().to_internal_value(data)
