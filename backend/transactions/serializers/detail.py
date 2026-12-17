"""Transaction detail, audit trail, counterpart and removal receipts."""

from typing import Any

from drf_spectacular.utils import extend_schema_field
from rest_framework import serializers

from sips.queries import reconciliations_for
from sips.serializers import ReconciliationRow
from transactions.models import Transaction, TransactionStatusChange
from transactions.queries import status_history, transfer_partner
from transactions.serializers.listing import TransactionListRowSerializer
from transactions.serializers.receipts import ConfirmationRow


class StatusChangeRow(serializers.ModelSerializer[TransactionStatusChange]):
    """One actual change to the displayed transaction."""

    replacement_id = serializers.IntegerField(source="visible_replacement", allow_null=True)

    class Meta:
        """Expose before and after independently of today's transaction status."""

        model = TransactionStatusChange
        fields = ["id", "occurred_at", "previous_status", "new_status", "replacement_id"]


class TransactionDetail(ConfirmationRow):
    """Receipt detail with adjustment history and the opposite side of a transfer."""

    asset_is_listed = serializers.BooleanField(source="asset.is_listed", read_only=True)
    status_changes = serializers.SerializerMethodField()
    reconciliations = serializers.SerializerMethodField()
    transfer_partner = serializers.SerializerMethodField()

    class Meta(ConfirmationRow.Meta):
        """Add the audit facts to the read-only detail."""

        fields = [
            *ConfirmationRow.Meta.fields,
            "asset_is_listed",
            "status_changes",
            "reconciliations",
            "transfer_partner",
        ]

    @extend_schema_field(StatusChangeRow(many=True))
    def get_status_changes(self, obj: Transaction) -> Any:
        """Preserve the first successor separately from the later reviewed transaction."""
        return StatusChangeRow(status_history(obj), many=True).data

    @extend_schema_field(ReconciliationRow(many=True))
    def get_reconciliations(self, obj: Transaction) -> Any:
        """Find decisions associated with either of this owner's deductions."""
        return ReconciliationRow(reconciliations_for(obj), many=True).data

    @extend_schema_field(TransactionListRowSerializer(allow_null=True))
    def get_transfer_partner(self, obj: Transaction) -> Any:
        """Resolve the leg independently of the active filters or current page."""
        partner = transfer_partner(obj)
        if partner is None:
            return None
        return TransactionListRowSerializer(partner, context=self.context).data
