"""Read-only transaction filters and platform outcomes for the paginated ledger.

交易流水查询：分页筛选历史成交与待确认记录，按来源、类型、日期等维度过滤，展示平台确认结果。
"""

from datetime import date
from decimal import Decimal
from typing import Any, cast

from django.contrib.auth.models import User
from django.db import models
from rest_framework import serializers

from core.api import AssetChannelFilterSerializer
from core.fields import ISODateField
from transactions.domain.applications import expected_confirm_date
from transactions.domain.balances import replay_balances
from transactions.domain.ledger import CENT, ZERO, load_ledger
from transactions.models import RedemptionReceipt, Transaction, TransactionStatusChange
from transactions.serializers import TransactionRowSerializer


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


def transaction_rows(user: User, **params: Any) -> models.QuerySet[Transaction]:
    """Read the owner's filtered ledger with platform receipts and stable pagination order."""
    order = params.pop("ordering", "-trade_date")
    rows = Transaction.objects.filter(user=user, channel__user=user)
    if params.get("type") == "transfer":
        rows = rows.filter(type__in=[Transaction.Type.TRANSFER_IN, Transaction.Type.TRANSFER_OUT])
        del params["type"]
    dimensions = {
        "date_from": "trade_date__gte",
        "date_to": "trade_date__lte",
        "asset_code": "asset__code",
    }
    rows = rows.filter(**{dimensions.get(key, key): value for key, value in params.items()})
    field = models.F(order.removeprefix("-"))
    ordering = field.desc(nulls_last=True) if order.startswith("-") else field.asc(nulls_last=True)
    return (
        rows.order_by(ordering, "-pk")
        .select_related("asset", "channel__preset", "remainder_cancellation")
        .prefetch_related(
            "asset__rules",
            "receipts",
            models.Prefetch(
                "status_changes",
                queryset=TransactionStatusChange.objects.select_related("reconciliation").order_by(
                    "-occurred_at", "-pk"
                )[:1],
                to_attr="latest_changes",
            ),
        )
    )


def confirmed_units(tx: Transaction) -> Decimal:
    """Each OTC execution contributes exactly the units on its receipt."""
    return sum((fill.shares for fill in tx.receipts.all()), ZERO)


def cancelled_units(tx: Transaction) -> Decimal:
    """A platform cancellation can accompany the last fill or close deferred units later."""
    cancellation = getattr(tx, "remainder_cancellation", None)
    if cancellation:
        return cancellation.released_shares
    if any(fill.remainder == RedemptionReceipt.Remainder.CANCEL for fill in tx.receipts.all()):
        return (tx.shares or ZERO) - confirmed_units(tx)
    return ZERO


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

    def get_transfer_cost(self, obj: Transaction) -> str | None:
        """Show the replayed carry alongside the amount and FX originally booked on each leg."""
        if not obj.transfer_group or obj.status != Transaction.Status.CONFIRMED:
            return None
        key = (obj.user_id, obj.asset_id)
        cache = cast(dict[str, Any], self.context).setdefault("transfer_amounts", {})
        if key not in cache:
            cache[key] = {}
            replay_balances(
                load_ledger(obj.user, date.max, asset=obj.asset), transfer_amounts=cache[key]
            )
        amount = cache[key][obj.transfer_group]
        return str(amount.quantize(CENT))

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
        """Settled redemption units, including zero for a wholly failed application."""
        return f"{confirmed_units(obj):.4f}" if obj.type == "sell" and obj.venue == "otc" else None

    def get_cancelled_shares(self, obj: Transaction) -> str | None:
        """Unfilled redemption units cancelled by the platform."""
        return f"{cancelled_units(obj):.4f}" if obj.type == "sell" and obj.venue == "otc" else None

    def get_remaining_shares(self, obj: Transaction) -> str | None:
        """Units still reserved by an outstanding OTC redemption."""
        if obj.type != "sell" or obj.venue != "otc":
            return None
        if obj.status != "pending":
            return "0.0000"
        return f"{(obj.shares or ZERO) - confirmed_units(obj) - cancelled_units(obj):.4f}"
