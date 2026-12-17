"""校验清空请求，声明预览与清空共用的回执。"""

from collections.abc import Mapping
from typing import Any

from drf_spectacular.utils import inline_serializer
from rest_framework import serializers

from data_management.services import SCOPE

DATA_COUNTS = inline_serializer(
    name="DataCounts",
    fields={key: serializers.IntegerField(min_value=0) for key in ("user_id", *SCOPE)},
)


class DataClearSerializer(serializers.Serializer[dict[str, Any]]):
    """确认文字不裁剪空白。用户编号只检查预览后是否切换了账号。"""

    confirm_text = serializers.CharField(trim_whitespace=False)
    user_id = serializers.IntegerField()

    def to_internal_value(self, data: Any) -> dict[str, Any]:
        """拒绝额外字段，不能将清空目标指定为其他用户。"""
        if isinstance(data, Mapping):
            if unknown := data.keys() - self.fields.keys():
                raise serializers.ValidationError(dict.fromkeys(unknown, "不允许写入此字段"))
            if "user_id" in data and (
                type(data["user_id"]) is not int or data["user_id"] != self.context["user"].pk
            ):
                raise serializers.ValidationError({"user_id": "账号已切换，请重新核对账本"})
        return super().to_internal_value(data)

    def validate_confirm_text(self, value: str) -> str:
        """仅在口令逐字相符时删除。"""
        if value != "确认删除":
            raise serializers.ValidationError("请输入「确认删除」")
        return value
