"""OTC outcome and confirmation-date query inputs."""

from decimal import Decimal
from typing import Any

from rest_framework import serializers
from rest_framework.exceptions import ValidationError

from transactions.domain.amounts import PRICE, UNIT
from transactions.domain.ledger import CENT, ZERO
from transactions.models import RedemptionReceipt, Transaction

Remainder = RedemptionReceipt.Remainder


class OutcomeSerializer(serializers.Serializer[Any]):
    """Validate precision before interpreting the selected platform outcome."""

    outcome = serializers.ChoiceField(
        choices=["confirmed", "failed", "cancel_remainder"], default="confirmed"
    )
    confirm_date = serializers.DateField(required=False)
    effective_application_date = serializers.DateField(required=False, allow_null=True)
    failed_on = serializers.DateField(required=False)
    cancelled_on = serializers.DateField(required=False)
    confirmed_amount = serializers.DecimalField(18, 2, min_value=CENT, required=False)
    shares = serializers.DecimalField(18, 4, min_value=UNIT, required=False)
    nav = serializers.DecimalField(12, 4, min_value=PRICE, required=False)
    fee = serializers.DecimalField(12, 2, min_value=ZERO, allow_null=True, required=False)
    net_proceeds = serializers.DecimalField(18, 2, min_value=ZERO, required=False)
    fx_rate = serializers.DecimalField(18, 6, min_value=Decimal("0.000001"), required=False)
    remainder_action = serializers.ChoiceField(
        choices=[Remainder.CANCEL, Remainder.DEFER], required=False
    )
    client_request_id = serializers.UUIDField(required=False)
    version = serializers.DateTimeField(required=False)

    def validate(self, attrs: dict[str, Any]) -> dict[str, Any]:
        """A failure or independent cancellation carries no fill, fee or payment fields."""
        kind = self.context["order"].type
        outcome = attrs["outcome"]
        if outcome == "failed":
            allowed = {"outcome", "failed_on", "version"}
        elif outcome == "cancel_remainder":
            allowed = {"outcome", "cancelled_on", "client_request_id", "version"}
        else:
            allowed = {
                "outcome",
                "confirm_date",
                "effective_application_date",
                "shares",
                "nav",
                "fee",
                "version",
            }
            if kind == Transaction.Type.BUY:
                allowed.add("confirmed_amount")
            else:
                allowed.update({"remainder_action", "net_proceeds", "client_request_id", "fx_rate"})
        extra = self.initial_data.keys() - allowed
        if extra:
            raise ValidationError({key: "此结果不接受该字段" for key in extra})
        return attrs


class EffectiveDateSerializer(serializers.Serializer[Any]):
    """A platform T being reviewed in the confirmation dialog."""

    effective_application_date = serializers.DateField()


class ExpectedDateSerializer(serializers.Serializer[Any]):
    """The read-only estimated date calculated from the proposed T."""

    expected_confirm_date = serializers.DateField(allow_null=True)
