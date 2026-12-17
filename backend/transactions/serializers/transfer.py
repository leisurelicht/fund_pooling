"""Inputs for the two ends of a paired transfer."""

from decimal import Decimal
from typing import Any

from rest_framework import serializers
from rest_framework.exceptions import ValidationError

from market_data.models import Asset
from transactions.domain.ledger import ZERO
from transactions.models import Transaction
from transactions.serializers.common import HoldingDateSerializer


class TransferIdentity(serializers.Serializer[Any]):
    """A retry can retrieve its pair regardless of changes to the source holding."""

    client_request_id = serializers.UUIDField(required=False, allow_null=True)


class TransferInput(HoldingDateSerializer, TransferIdentity):
    """Only the units, date, two endpoints and optional platform fee are writable."""

    trade_date = serializers.DateField()
    asset_code = serializers.SlugRelatedField(slug_field="code", queryset=Asset.objects.all())
    from_channel_id = serializers.IntegerField(min_value=1)
    to_channel_id = serializers.IntegerField(min_value=1)
    from_venue = serializers.ChoiceField(choices=Transaction.Venue.choices)
    to_venue = serializers.ChoiceField(choices=Transaction.Venue.choices)
    shares = serializers.DecimalField(18, 4, min_value=Decimal("0.0001"))
    fee = serializers.DecimalField(12, 2, min_value=ZERO, default=ZERO, allow_null=True)

    def validate(self, attrs: dict[str, Any]) -> dict[str, Any]:
        """Require two distinct rows in the asset and reject caller-supplied cost or FX."""
        if unknown := self.initial_data.keys() - self.fields.keys():
            raise ValidationError({key: "转移不接受此字段" for key in unknown})
        if (attrs["from_channel_id"], attrs["from_venue"]) == (
            attrs["to_channel_id"],
            attrs["to_venue"],
        ):
            raise ValidationError("转出与转入必须是不同的渠道或场所")
        if attrs["to_venue"] == Transaction.Venue.EXCHANGE and not attrs["asset_code"].is_listed:
            raise ValidationError({"to_venue": "该资产没有场内交易场所"})
        return attrs
