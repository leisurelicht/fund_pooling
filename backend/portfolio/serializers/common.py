"""Shared date, filter and percentage constraints."""

from __future__ import annotations

from datetime import date
from typing import Any

from rest_framework import serializers

TWO_DECIMAL_PERCENT_PATTERN = r"^-?[0-9]+\.[0-9]{2}$"


class SnapshotRangeDateField(serializers.DateField):
    """Require a full YYYY-MM-DD calendar date on the range endpoint."""

    def to_internal_value(self, value: Any) -> date:
        """Reject compact dates, week dates and unpadded months or days."""
        parsed = super().to_internal_value(value)
        if value != parsed.isoformat():
            raise serializers.ValidationError("请填写有效日期 YYYY-MM-DD")
        return parsed


class AssetChannelFilterSerializer(serializers.Serializer[Any]):
    """交易和定投计划共同支持的资产与渠道筛选。"""

    asset_code = serializers.CharField(required=False, max_length=8)
    channel_id = serializers.IntegerField(required=False, min_value=1)
