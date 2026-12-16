"""Strict input formats shared by DRF endpoints."""

from datetime import date
from typing import Any

from rest_framework import serializers


class ISODateField(serializers.DateField):
    """Require a full YYYY-MM-DD calendar date."""

    def to_internal_value(self, value: Any) -> date:
        """Reject compact dates, week dates and unpadded months or days."""
        parsed = super().to_internal_value(value)
        if value != parsed.isoformat():
            raise serializers.ValidationError("请填写有效日期 YYYY-MM-DD")
        return parsed
