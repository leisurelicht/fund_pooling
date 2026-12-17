"""同步任务的即时结果和已存状态。"""

from typing import Any

from rest_framework import serializers

from quote_sync.models import QuoteSyncState


class SyncFailureSerializer(serializers.Serializer[Any]):
    """一项尚未补齐的价格或汇率。"""

    code = serializers.CharField()
    kind = serializers.CharField()
    date = serializers.DateField()
    reason = serializers.CharField()


class QuoteSyncStateSerializer(serializers.ModelSerializer[QuoteSyncState]):
    """只读展示最近的价格、汇率同步时间和未能取得的行情。"""

    last_sync_failures = SyncFailureSerializer(many=True, read_only=True)

    class Meta:
        """用户偏好通过独立接口维护。"""

        model = QuoteSyncState
        fields = ("price_synced_at", "fx_synced_at", "last_sync_failures")
        read_only_fields = fields


class SyncCountsSerializer(serializers.Serializer[Any]):
    """按资产或币种对去重计数。"""

    success = serializers.IntegerField(min_value=0)
    failed = serializers.IntegerField(min_value=0)


class PriceSyncResultSerializer(SyncCountsSerializer):
    """当次仍缺失的已到期价格。"""

    failures = SyncFailureSerializer(many=True)


class QuoteSyncResultSerializer(serializers.Serializer[Any]):
    """手动同步的两个来源分别计数，完整失败清单由状态接口返回。"""

    price = PriceSyncResultSerializer()
    fx = SyncCountsSerializer()
    as_of = serializers.DateTimeField()
