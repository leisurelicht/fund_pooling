"""Reviewed versions and results of voiding and restoring ledger entries."""

from typing import Any

from rest_framework import serializers
from rest_framework.exceptions import ValidationError

from sips.services.reconciliation import DECISIONS
from transactions.serializers.listing import TransactionListRowSerializer


class VoidInput(serializers.Serializer[Any]):
    """An optional reviewed version prevents voiding a newly changed row from a stale dialog."""

    version = serializers.DateTimeField(required=False)


class RestoreInput(serializers.Serializer[Any]):
    """A plain restore identifies its void; a decision identifies both reviewed versions."""

    void_id = serializers.IntegerField(min_value=1)
    replacement_id = serializers.IntegerField(min_value=1, required=False)
    original_version = serializers.DateTimeField(required=False)
    replacement_version = serializers.DateTimeField(required=False)
    decision = serializers.ChoiceField(choices=list(DECISIONS), required=False)
    client_request_id = serializers.UUIDField(required=False)

    def validate(self, attrs: dict[str, Any]) -> dict[str, Any]:
        """Require a complete, unambiguous statement before taking any action."""
        if self.initial_data.keys() - self.fields.keys():
            raise ValidationError("恢复请求含未知字段")
        if len(attrs) > 1 and attrs.keys() != self.fields.keys():
            raise ValidationError("核对须提供补位流水、两笔版本、扣款选择及请求幂等键")
        return attrs


class RestoreConflict(serializers.Serializer[Any]):
    """Fresh facts for a quota conflict; a plain ledger conflict can carry a dated shortfall."""

    detail = serializers.CharField()
    original = TransactionListRowSerializer(required=False)
    replacement = TransactionListRowSerializer(required=False, allow_null=True)
    candidates = TransactionListRowSerializer(many=True, required=False)
    can_reconcile = serializers.BooleanField(required=False)
    transaction_id = serializers.CharField(required=False)
    trade_date = serializers.DateField(required=False)
    shortfall = serializers.CharField(required=False)
