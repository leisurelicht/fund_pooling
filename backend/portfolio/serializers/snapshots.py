"""Snapshot history, range validation and recalculation results."""

from __future__ import annotations

from typing import Any

from django.utils import timezone
from rest_framework import serializers

from portfolio.domain.valuation import SHANGHAI
from portfolio.models import DailySnapshot

from .common import SnapshotRangeDateField

MAX_RECALCULATION_DAYS = 365


class SnapshotRangeSerializer(serializers.Serializer[Any]):
    """Inclusive date bounds selected by the owner of the book."""

    from_date = SnapshotRangeDateField()
    to_date = SnapshotRangeDateField()

    def validate(self, attrs: dict[str, Any]) -> dict[str, Any]:
        """Limit the number of calendar days before opening a write transaction."""
        days = (attrs["to_date"] - attrs["from_date"]).days + 1
        if days < 1:
            raise serializers.ValidationError({"to_date": "结束日期不能早于开始日期"})
        if days > MAX_RECALCULATION_DAYS:
            raise serializers.ValidationError({"to_date": "重算区间最多包含 365 天（含首尾）"})
        if attrs["to_date"] > timezone.localdate(timezone=SHANGHAI):
            raise serializers.ValidationError({"to_date": "结束日期不能晚于今天"})
        return attrs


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
