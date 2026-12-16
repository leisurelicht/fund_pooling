"""同步任务的即时结果和已存状态。"""

from typing import Any

from rest_framework import serializers

from portfolio.models import QuoteSyncState
from portfolio.quotes.sync import Failure


class QuoteSyncStateSerializer(serializers.ModelSerializer[QuoteSyncState]):
    """只读展示最近的价格、汇率同步时间和未能取得的行情。"""

    last_sync_failures = serializers.SerializerMethodField()

    class Meta:
        """用户偏好通过独立接口维护。"""

        model = QuoteSyncState
        fields = ("price_synced_at", "fx_synced_at", "last_sync_failures")
        read_only_fields = fields

    def get_last_sync_failures(self, obj: QuoteSyncState) -> list[Failure]:
        """返回最近一次任务的失败明细。"""
        return obj.last_sync_failures


class SyncPricesResponseSerializer(serializers.Serializer[Any]):
    """手工同步价格的响应结构。"""

    price = serializers.DictField()
    fx = serializers.DictField()
    as_of = serializers.DateTimeField()
