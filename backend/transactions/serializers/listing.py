"""Ledger filters and display fields shared with the portfolio and transaction details."""

from datetime import date
from typing import Any, cast

from rest_framework import serializers

from core.api import AssetChannelFilterSerializer
from core.fields import ISODateField
from transactions.domain.applications import expected_confirm_date
from transactions.models import Transaction
from transactions.queries import TransactionFigures
from transactions.serializers.common import TransactionRowSerializer


class TransactionFilters(AssetChannelFilterSerializer):
    """Inclusive trade dates, exact book dimensions and a two-leg transfer filter."""

    type = serializers.ChoiceField(choices=[*Transaction.Type.values, "transfer"], required=False)
    # The DRF metaclass moves the query field into declared_fields before Field.__init__.
    source = serializers.ChoiceField(choices=Transaction.Source.choices, required=False)  # type: ignore[assignment]
    venue = serializers.ChoiceField(choices=Transaction.Venue.choices, required=False)
    status = serializers.ChoiceField(choices=Transaction.Status.choices, required=False)
    date_from = ISODateField(required=False)
    date_to = ISODateField(required=False)
    ordering = serializers.ChoiceField(
        choices=["trade_date", "-trade_date", "amount", "-amount"], default="-trade_date"
    )

    def validate(self, attrs: dict[str, Any]) -> dict[str, Any]:
        """Reject unsupported plan lookups and reversed date intervals."""
        if "create_request_id" in self.initial_data:
            raise serializers.ValidationError({"create_request_id": "该筛选仅用于定投计划"})
        if attrs.get("date_from", date.min) > attrs.get("date_to", date.max):
            raise serializers.ValidationError({"date_to": "结束日期不能早于开始日期"})
        return attrs


class TransactionListRowSerializer(TransactionRowSerializer):
    """Original application with the amounts and outstanding units visible on a platform receipt."""

    realized_gain = serializers.SerializerMethodField()
    refund_amount = serializers.DecimalField(18, 2, read_only=True, allow_null=True)
    transfer_cost = serializers.SerializerMethodField()
    confirmed_shares = serializers.SerializerMethodField()
    cancelled_shares = serializers.SerializerMethodField()
    remaining_shares = serializers.SerializerMethodField()
    restorable_void_id = serializers.IntegerField(allow_null=True, read_only=True)

    class Meta(TransactionRowSerializer.Meta):
        """List-only accounting projections; create and asset-detail contracts stay independent."""

        fields = [
            *TransactionRowSerializer.Meta.fields,
            "refund_amount",
            "transfer_cost",
            "confirmed_shares",
            "cancelled_shares",
            "remaining_shares",
            "restorable_void_id",
        ]

    @property
    def figures(self) -> TransactionFigures:
        """Keep derived costs and receipt balances scoped to this response."""
        context = cast(dict[str, Any], self.context)
        if "figures" not in context:
            context["figures"] = TransactionFigures()
        return cast(TransactionFigures, context["figures"])

    def get_transfer_cost(self, obj: Transaction) -> str | None:
        """Show replayed cost alongside the originally recorded amount."""
        cost = self.figures.transfer_cost(obj)
        return str(cost) if cost is not None else None

    def get_realized_gain(self, obj: Transaction) -> str | None:
        """Only an opening position carries historical realized gains in CNY."""
        return (
            str(obj.realized_gain)
            if obj.type == "opening_balance" and obj.realized_gain is not None
            else None
        )

    def get_expected_confirm_date(self, obj: Transaction) -> date | None:
        """Use this page's prefetched product notices for pending subscriptions."""
        if obj.type == "buy" and obj.venue == "otc" and obj.status == "pending":
            return expected_confirm_date(
                obj.asset, obj.effective_application_date, list(obj.asset.rules.all())
            )
        return None

    def get_confirmed_shares(self, obj: Transaction) -> str | None:
        """The sum of settled units on this redemption."""
        units = self.figures.redemption_units(obj)
        return f"{units.confirmed:.4f}" if units else None

    def get_cancelled_shares(self, obj: Transaction) -> str | None:
        """Unfilled units released by the platform."""
        units = self.figures.redemption_units(obj)
        return f"{units.cancelled:.4f}" if units else None

    def get_remaining_shares(self, obj: Transaction) -> str | None:
        """Units still reserved by an outstanding redemption."""
        units = self.figures.redemption_units(obj)
        return f"{units.remaining:.4f}" if units else None


class RecentTransactionSerializer(TransactionListRowSerializer):
    """Show the same settlement amounts, units and partial outcomes as the ledger."""

    class Meta(TransactionListRowSerializer.Meta):
        """Exclude list-specific actions and the additional transfer-cost replay."""

        fields = [
            *TransactionRowSerializer.Meta.fields,
            "confirmed_shares",
            "remaining_shares",
            "cancelled_shares",
            "refund_amount",
        ]
