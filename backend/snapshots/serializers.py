"""Snapshot history, range validation and recalculation results."""

from __future__ import annotations

from typing import Any

from django.utils import timezone
from rest_framework import serializers

from core.fields import ISODateField
from market_data.calendar import SHANGHAI
from snapshots.models import DailySnapshot
from snapshots.ranges import MAX_RECALCULATION_DAYS


class SnapshotRangeSerializer(serializers.Serializer[Any]):
    """Inclusive calendar dates for automatic backfill and manual recalculation."""

    from_date = ISODateField()
    to_date = ISODateField()

    def validate(self, attrs: dict[str, Any]) -> dict[str, Any]:
        """Limit the number of calendar days before opening a write transaction."""
        days = (attrs["to_date"] - attrs["from_date"]).days + 1
        if days < 1:
            raise serializers.ValidationError({"to_date": "结束日期不能早于开始日期"})
        if days > MAX_RECALCULATION_DAYS:
            raise serializers.ValidationError(
                {"to_date": f"重算区间最多包含 {MAX_RECALCULATION_DAYS} 天（含首尾）"}
            )
        if attrs["to_date"] > timezone.localdate(timezone=SHANGHAI):
            raise serializers.ValidationError({"to_date": "结束日期不能晚于今天"})
        return attrs


class RebuildStatusSerializer(serializers.Serializer[Any]):
    """The current book's unfinished work and safe, bounded manual recovery ranges."""

    status = serializers.ChoiceField(choices=["idle", "pending", "syncing", "delayed", "failed"])
    ranges = SnapshotRangeSerializer(many=True)
    error = serializers.CharField(allow_blank=True)
    settled_count = serializers.IntegerField(
        required=False, help_text="空闲时返回已日结的快照数，包含期初基准，不含试算。"
    )
    history_updated_at = serializers.DateTimeField(
        required=False, allow_null=True, help_text="空闲时返回最近一次快照写入或收益修复时间。"
    )


class SkippedDaySerializer(serializers.Serializer[Any]):
    """The date and reason shown for an unsuccessful day."""

    date = serializers.DateField()
    reason = serializers.CharField()


class RecalculateResultSerializer(serializers.Serializer[Any]):
    """Chronological accounting of the selected days."""

    recalculated = serializers.ListField(child=serializers.DateField())
    skipped = SkippedDaySerializer(many=True)
    total = serializers.IntegerField()


class SnapshotSerializer(serializers.ModelSerializer[DailySnapshot]):
    """Persisted CNY values and the reason for any missing daily return."""

    class Meta:
        """Public fields of a single daily result."""

        model = DailySnapshot
        fields = (
            "date",
            "pending_close",
            "total_market_value",
            "remaining_cost",
            "holding_gain",
            "realized_gain",
            "in_transit",
            "net_inflow",
            "daily_gain",
            "daily_gain_pct",
            "daily_gain_reason",
            "missing_price",
            "missing_fx",
        )
