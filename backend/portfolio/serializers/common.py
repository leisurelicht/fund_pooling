"""Shared ledger filters and percentage constraints."""

from __future__ import annotations

from typing import Any

from rest_framework import serializers

TWO_DECIMAL_PERCENT_PATTERN = r"^-?[0-9]+\.[0-9]{2}$"


class AssetChannelFilterSerializer(serializers.Serializer[Any]):
    """交易和定投计划共同支持的资产与渠道筛选。"""

    asset_code = serializers.CharField(required=False, max_length=8)
    channel_id = serializers.IntegerField(required=False, min_value=1)
