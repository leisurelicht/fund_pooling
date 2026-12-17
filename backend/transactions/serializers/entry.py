"""Manual entries, correction fields and snapshot recalculation suggestions."""

from typing import Any

from rest_framework import serializers
from rest_framework.exceptions import ValidationError

from market_data.models import Asset
from transactions.domain.amounts import PRICE
from transactions.domain.entry import CREATE_TYPES
from transactions.domain.ledger import ZERO
from transactions.models import Transaction
from transactions.serializers.common import HoldingDateSerializer


class EntryIdentity(serializers.Serializer[Any]):
    """Fields sufficient to replay an authenticated owner's earlier successful request."""

    type = serializers.ChoiceField(choices=CREATE_TYPES)
    client_request_id = serializers.UUIDField(required=False, allow_null=True)


class TradeFields(HoldingDateSerializer):
    """Platform facts shared by entry and correction of an unfilled application."""

    trade_date = serializers.DateField()
    venue = serializers.ChoiceField(choices=Transaction.Venue.choices)
    amount = serializers.DecimalField(18, 2, required=False, allow_null=True, min_value=ZERO)
    shares = serializers.DecimalField(18, 4, required=False, allow_null=True)
    nav = serializers.DecimalField(12, 4, required=False, allow_null=True, min_value=PRICE)
    fee = serializers.DecimalField(12, 2, required=False, allow_null=True, min_value=ZERO)
    fx_rate = serializers.DecimalField(18, 6, required=False, allow_null=True)
    effective_application_date = serializers.DateField(required=False, allow_null=True)
    notes = serializers.CharField(default="", allow_blank=True, allow_null=True)

    def validate(self, attrs: dict[str, Any]) -> dict[str, Any]:
        """Never silently drop unknown fields when correcting an application."""
        if self.initial_data.keys() - self.fields.keys():
            raise ValidationError("请仅提交允许修改的交易字段")
        return attrs

    def validate_notes(self, value: str | None) -> str:
        """Store an omitted, blank or null optional note as the model’s empty text."""
        return value or ""


class EntrySerializer(TradeFields, EntryIdentity):
    """Accept platform facts for one ledger entry."""

    asset_code = serializers.SlugRelatedField(slug_field="code", queryset=Asset.objects.all())
    channel_id = serializers.IntegerField(min_value=1)
    realized_gain = serializers.DecimalField(18, 2, required=False, allow_null=True)
    sip_plan_id = serializers.IntegerField(required=False, allow_null=True, min_value=1)
    submitted_at = serializers.DateTimeField(required=False, allow_null=True)

    def validate(self, attrs: dict[str, Any]) -> dict[str, Any]:
        """Reject extra fields instead of silently ignoring them."""
        unknown = self.initial_data.keys() - self.fields.keys()
        if unknown:
            raise ValidationError({key: "创建交易不接受此字段" for key in unknown})
        return attrs


class RateQuery(HoldingDateSerializer):
    """Currency and date for a historical entry, including its first-ever position."""

    currency = serializers.ChoiceField(choices=Asset.Currency.choices)


class RateSuggestion(serializers.Serializer[Any]):
    """Optional dated CNY conversion rate."""

    fx_rate = serializers.DecimalField(18, 6, allow_null=True)


class HoldingOptionSerializer(serializers.Serializer[Any]):
    """The exact row and suggested exchange rate used by the entry form."""

    asset_code = serializers.CharField()
    asset_name = serializers.CharField()
    channel_id = serializers.IntegerField()
    channel_name = serializers.CharField()
    venue = serializers.CharField()
    currency = serializers.CharField()
    available_shares = serializers.DecimalField(max_digits=18, decimal_places=4)
    valuation_fx_rate = serializers.DecimalField(max_digits=18, decimal_places=6, allow_null=True)
