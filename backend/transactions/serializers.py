"""Transaction fields shared by entry, ledger and asset detail."""

from __future__ import annotations

from datetime import date
from typing import Any

from django.utils import timezone
from rest_framework import serializers
from rest_framework.exceptions import ValidationError

from transactions.domain.applications import expected_confirm_date
from transactions.models import Transaction


class TransactionRowSerializer(serializers.ModelSerializer[Transaction]):
    """A posted ledger entry with its asset, channel, currency and venue."""

    asset_code = serializers.CharField(source="asset.code")
    asset_name = serializers.CharField(source="asset.name")
    asset_type = serializers.CharField(source="asset.type")
    currency = serializers.CharField(source="asset.currency")
    channel_name = serializers.CharField(source="channel.display_name")

    version = serializers.DateTimeField(source="updated_at", read_only=True)
    expected_confirm_date = serializers.SerializerMethodField()

    def get_expected_confirm_date(self, obj: Transaction) -> date | None:
        """Estimate pending subscription confirmation from its effective application date."""
        if obj.type == "buy" and obj.venue == "otc" and obj.status == "pending":
            return expected_confirm_date(obj.asset, obj.effective_application_date)
        return None

    class Meta:
        """Transaction facts used by the entry confirmation and asset detail."""

        model = Transaction
        fields = [
            "id",
            "asset_code",
            "asset_name",
            "asset_type",
            "currency",
            "channel_id",
            "channel_name",
            "venue",
            "type",
            "trade_date",
            "status",
            "amount",
            "shares",
            "nav",
            "fee",
            "fx_rate",
            "source",
            "notes",
            "confirm_date",
            "sip_plan_id",
            "effective_application_date",
            "expected_confirm_date",
            "version",
            "confirmed_amount",
            "net_proceeds",
            "transfer_group",
            "realized_gain",
            "failed_on",
        ]


ACTION_TYPES = (
    Transaction.Type.CASH_DIVIDEND,
    Transaction.Type.REINVEST_DIVIDEND,
    Transaction.Type.SHARE_ADJUSTMENT,
)


class HoldingDateSerializer(serializers.Serializer[Any]):
    """The entitlement or adjustment date supplied by the platform."""

    trade_date = serializers.DateField(default=timezone.localdate)

    def validate_trade_date(self, value: date) -> date:
        """Only completed business events can be recorded."""
        if value > timezone.localdate():
            raise ValidationError("交易日期不能晚于今天")
        return value
