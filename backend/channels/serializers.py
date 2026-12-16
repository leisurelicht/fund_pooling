"""分离系统目录、个人渠道展示与可写字段。"""

from __future__ import annotations

from typing import Any

from rest_framework import serializers

from channels.models import Channel, UserChannel


class ChannelSerializer(serializers.ModelSerializer[Channel]):
    """系统目录附带当前用户的添加、归档状态。"""

    user_channel_id = serializers.IntegerField(read_only=True, allow_null=True)
    is_archived = serializers.BooleanField(read_only=True)

    class Meta:
        """目录只读，不包含用户的私人名称或别名。"""

        model = Channel
        fields = ["id", "name", "type", "user_channel_id", "is_archived"]
        read_only_fields = fields


class UserChannelSerializer(serializers.ModelSerializer[UserChannel]):
    """名称和类型统一返回实际展示值，id 始终是个人渠道主键。"""

    name = serializers.CharField(source="display_name", read_only=True)
    type = serializers.ChoiceField(
        source="display_type", choices=Channel.Type.choices, read_only=True, allow_blank=True
    )
    preset_id = serializers.IntegerField(read_only=True, allow_null=True)
    preset_name = serializers.CharField(source="preset.name", read_only=True, allow_null=True)
    alias = serializers.CharField(read_only=True)
    is_used = serializers.BooleanField(read_only=True, default=False)

    class Meta:
        """个人渠道详情。"""

        model = UserChannel
        fields = [
            "id",
            "name",
            "type",
            "preset_id",
            "preset_name",
            "alias",
            "is_default",
            "is_archived",
            "is_used",
        ]
        read_only_fields = fields


class UserChannelWriteSerializer(serializers.ModelSerializer[UserChannel]):
    """添加预置渠道传 preset_id 和可选别名，私有渠道传名称与类型。"""

    preset_id = serializers.IntegerField(min_value=1, max_value=2**63 - 1, required=False)
    alias = serializers.CharField(max_length=64, allow_blank=True, required=False)
    name = serializers.CharField(max_length=64, required=False)
    type = serializers.ChoiceField(choices=Channel.Type.choices, required=False)

    class Meta:
        """来源和所有者一经创建不能改变。"""

        model = UserChannel
        fields = ["preset_id", "alias", "name", "type", "is_default", "is_archived"]

    def validate(self, attrs: dict[str, Any]) -> dict[str, Any]:
        """保护系统目录，拒绝混用两种来源及无效的默认状态。"""
        instance = self.instance
        if instance is not None and "preset_id" in attrs:
            raise serializers.ValidationError({"preset_id": "已有渠道不能更换来源"})
        if (instance and instance.preset_id) or "preset_id" in attrs:
            if "name" in attrs or "type" in attrs:
                raise serializers.ValidationError({"alias": "预置渠道只能设置个人别名"})
            if "alias" in attrs:
                attrs["name"] = attrs.pop("alias")
        elif "alias" in attrs:
            raise serializers.ValidationError({"name": "请直接设置私有渠道名称"})
        elif instance is None and not {"name", "type"} <= attrs.keys():
            raise serializers.ValidationError({"name": "请填写私有渠道名称和类型"})

        is_archived = attrs.get("is_archived", instance.is_archived if instance else False)
        if attrs.get("is_default") is True and is_archived:
            raise serializers.ValidationError(
                {"is_default": "已归档的渠道不能设为默认，请先取消归档"}
            )
        if attrs.get("is_default") is False and instance is not None and instance.is_default:
            raise serializers.ValidationError(
                {"is_default": "默认渠道不能直接取消，请将其他渠道设为默认"}
            )
        if is_archived:
            attrs["is_default"] = False
        return attrs

    def to_representation(self, instance: UserChannel) -> dict[str, Any]:
        """写入后返回包含显示名称、用户状态和引用情况的完整记录。"""
        return UserChannelSerializer(instance).data
