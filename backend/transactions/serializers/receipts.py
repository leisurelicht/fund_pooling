"""Build transaction receipts with the calendar ranges affected by each posting."""

import json
from datetime import date
from typing import Any

from drf_spectacular.utils import extend_schema_field
from rest_framework import serializers
from rest_framework.renderers import JSONRenderer

from snapshots.ranges import recalculate_ranges
from snapshots.serializers import SnapshotRangeSerializer
from transactions.domain.ledger import first_posting_date
from transactions.models import RedemptionCancellation, RedemptionReceipt, Transaction
from transactions.serializers.common import TransactionRowSerializer
from transactions.serializers.listing import TransactionListRowSerializer


class EntryResultSerializer(TransactionRowSerializer):
    """A posted entry with the affected dates, independent of asynchronous job progress."""

    recalculate_ranges = serializers.SerializerMethodField()

    class Meta(TransactionRowSerializer.Meta):
        """Include the affected intervals in both created and idempotent responses."""

        fields = [*TransactionRowSerializer.Meta.fields, "recalculate_ranges"]

    @extend_schema_field(SnapshotRangeSerializer(many=True))
    def get_recalculate_ranges(self, order: Transaction) -> list[dict[str, date]]:
        """Describe the posting's interval even when no previous close exists."""
        return recalculate_ranges(order.user_id, first_posting_date(order))


class ReceiptSerializer(serializers.ModelSerializer[RedemptionReceipt]):
    """A single dated redemption fill in its settlement currency."""

    class Meta:
        """Expose the platform facts and the key identifying the accepted fill."""

        model = RedemptionReceipt
        fields = [
            "id",
            "client_request_id",
            "confirm_date",
            "shares",
            "nav",
            "amount",
            "fee",
            "net_proceeds",
            "fx_rate",
            "remainder",
        ]


class CancellationSerializer(serializers.ModelSerializer[RedemptionCancellation]):
    """A dated release without settlement, fee or cash flow."""

    class Meta:
        """Expose the unique closure of a deferred balance."""

        model = RedemptionCancellation
        fields = ["client_request_id", "cancelled_on", "released_shares"]


class ConfirmationRow(TransactionListRowSerializer):
    """Confirmation detail includes each actual fill and any independent cancellation."""

    receipts = ReceiptSerializer(many=True, read_only=True)
    remainder_cancellation = CancellationSerializer(read_only=True, allow_null=True)
    recalculate_ranges = serializers.SerializerMethodField()

    class Meta(TransactionListRowSerializer.Meta):
        """Extend the ledger row with the history shown in the confirmation dialog."""

        fields = [
            *TransactionListRowSerializer.Meta.fields,
            "receipts",
            "remainder_cancellation",
            "recalculate_ranges",
        ]

    @extend_schema_field(SnapshotRangeSerializer(many=True))
    def get_recalculate_ranges(self, order: Transaction) -> list[dict[str, date]]:
        """Describe the affected history starting with the registered event."""
        return recalculate_ranges(order.user_id, self.context.get("since"))


class DeletedTransactionSerializer(serializers.Serializer[Any]):
    """Optional receipt including the effects of the deleted posting."""

    id = serializers.IntegerField()
    trade_date = serializers.DateField()
    recalculate_ranges = SnapshotRangeSerializer(many=True)

    @classmethod
    def for_order(
        cls, pk: int, order: Transaction, since: date | None
    ) -> "DeletedTransactionSerializer":
        """Use the original key because deleting a Django instance clears its primary key."""
        return cls(
            {
                "id": pk,
                "trade_date": order.trade_date,
                "recalculate_ranges": recalculate_ranges(order.user_id, since),
            }
        )


def reconciliation_receipt(order: Transaction, since: date | None) -> dict[str, Any]:
    """Materialize the exact public receipt, including date ranges, for a keyed replay."""
    row = ConfirmationRow(order, context={"since": since}).data
    return json.loads(JSONRenderer().render(row))
