"""Read ledger details and correct or remove an unfilled application.

交易详情与纠错：读取单笔交易完整信息，支持待确认手动交易的字段修改与删除，以及待确认定投的本笔实扣金额更正。
"""

from datetime import date
from typing import Any, cast

from django.contrib.auth.models import User
from django.db import transaction
from django.db.models import Case, Q, When
from django.shortcuts import get_object_or_404
from drf_spectacular.utils import OpenApiParameter, extend_schema, extend_schema_field
from rest_framework import permissions, serializers
from rest_framework.exceptions import ValidationError
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.views import APIView

from portfolio.domain.ledger import ZERO, load_ledger
from portfolio.domain.ledger_writes import LedgerConflict, validate_share_history
from portfolio.models import Transaction, TransactionStatusChange
from portfolio.transactions.confirm import ConfirmationRow, check_version, locked_order
from portfolio.transactions.entry import TradeFields, validate_entry, validate_fill
from portfolio.transactions.queries import TransactionListRowSerializer
from sips.models import SIPReconciliation
from snapshots.ranges import recalculate_ranges
from snapshots.serializers import SnapshotRangeSerializer

REVIEWED_VERSION = OpenApiParameter(
    "X-Transaction-Version",
    location=OpenApiParameter.HEADER,
    description="打开修改或删除窗口时的版本",
)


class StatusChangeRow(serializers.ModelSerializer[TransactionStatusChange]):
    """One actual change to the displayed transaction."""

    replacement_id = serializers.IntegerField(source="visible_replacement", allow_null=True)

    class Meta:
        """Expose before and after independently of today's transaction status."""

        model = TransactionStatusChange
        fields = ["id", "occurred_at", "previous_status", "new_status", "replacement_id"]


class ReconciliationRow(serializers.ModelSerializer[SIPReconciliation]):
    """Platform statement decision accessible from either ledger row."""

    original_id = serializers.IntegerField(source="change.transaction_id")
    replacement_id = serializers.SerializerMethodField()

    def get_replacement_id(self, obj: SIPReconciliation) -> int | None:
        """Keep pre-slot decisions readable alongside the actual counterpart of later chains."""
        return obj.reviewed_replacement_id or obj.change.replacement_id

    decision = serializers.CharField(source="get_decision_display")

    class Meta:
        """Use the dated decision even when neither row changed."""

        model = SIPReconciliation
        fields = ["occurred_at", "original_id", "replacement_id", "decision"]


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
        changes = obj.status_changes.annotate(
            visible_replacement=Case(When(replacement__user_id=obj.user_id, then="replacement_id"))
        ).order_by("occurred_at", "pk")
        return StatusChangeRow(changes, many=True).data

    @extend_schema_field(ReconciliationRow(many=True))
    def get_reconciliations(self, obj: Transaction) -> Any:
        """Find decisions associated with either of this owner's deductions."""
        decisions = (
            SIPReconciliation.objects.filter(
                Q(change__transaction=obj)
                | Q(reviewed_replacement=obj)
                | Q(reviewed_replacement__isnull=True, change__replacement=obj),
                Q(reviewed_replacement__user_id=obj.user_id)
                | Q(reviewed_replacement__isnull=True, change__replacement__user_id=obj.user_id),
                change__transaction__user_id=obj.user_id,
            )
            .select_related("change")
            .order_by("occurred_at", "pk")
        )
        return ReconciliationRow(decisions, many=True).data

    @extend_schema_field(TransactionListRowSerializer(allow_null=True))
    def get_transfer_partner(self, obj: Transaction) -> Any:
        """Resolve the leg independently of the active filters or current page."""
        if obj.transfer_group:
            partner = (
                Transaction.objects.filter(user_id=obj.user_id, transfer_group=obj.transfer_group)
                .exclude(pk=obj.pk)
                .first()
            )
            if partner:
                return TransactionListRowSerializer(partner, context=self.context).data
        return None


def require_unfilled(order: Transaction, *, deleting: bool) -> None:
    """Check the committed status and receipt history before interpreting a request."""
    if order.status == Transaction.Status.CONFIRMED:
        raise LedgerConflict(
            "已确认交易只能撤销，不能删除" if deleting else "已确认交易不能修改，请撤销后重录"
        )
    if order.status != Transaction.Status.PENDING:
        raise LedgerConflict("仅待确认交易可修改或删除")
    if order.receipts.exists():
        raise LedgerConflict("已有成交回单，不能整笔作废、修改或删除，请核对平台结果")
    if order.source == Transaction.Source.SIP:
        if deleting:
            raise LedgerConflict("定投生成的待确认交易只能作废，不能删除")
        if not (order.venue == Transaction.Venue.OTC and order.type == Transaction.Type.BUY):
            raise LedgerConflict("仅待确认场外定投买入可更正实扣金额")


def check_review(request: Request, order: Transaction) -> None:
    """A stale dialog cannot overwrite or delete a different correction."""
    if version := request.headers.get(REVIEWED_VERSION.name):
        check_version(
            order, {"version": serializers.DateTimeField().run_validation(version)}, required=False
        )


def corrections(order: Transaction, request: Request) -> dict[str, Any]:
    """Validate submitted facts against the rest of the locked original entry."""
    form = TradeFields(data=request.data, partial=True)
    form.is_valid(raise_exception=True)
    allowed = {"amount"} if order.source == Transaction.Source.SIP else set(form.fields.keys())
    if not form.initial_data or form.initial_data.keys() - allowed:
        raise ValidationError(
            "定投仅可修改实扣金额"
            if order.source == Transaction.Source.SIP
            else "请仅提交允许修改的交易字段"
        )
    changes = dict(form.validated_data)
    if order.source == Transaction.Source.SIP:
        validate_fill({"type": order.type, "fee": order.fee or ZERO, **changes}, otc=True)
        return changes
    if order.type not in (Transaction.Type.BUY, Transaction.Type.SELL):
        raise LedgerConflict("仅待确认买卖申请可修改")
    facts = {key: getattr(order, key) for key in form.fields.keys()}
    facts.update(changes)
    if facts["venue"] == Transaction.Venue.EXCHANGE:
        # A corrected exchange execution has no OTC platform application date.
        facts["effective_application_date"] = changes.get("effective_application_date")
    result = validate_entry(dict(facts, asset_code=order.asset, type=order.type))
    return {
        key: result[key] for key in (*form.fields.keys(), "status", "net_proceeds") if key in result
    }


class DeletedTransactionSerializer(serializers.Serializer[Any]):
    """Optional post-delete receipt for a caller offering manual snapshot recalculation."""

    id = serializers.IntegerField()
    trade_date = serializers.DateField()
    recalculate_ranges = SnapshotRangeSerializer(many=True)


class TransactionDetailView(APIView):
    """Apply edits and deletions to the same owned row used for receipt and history detail."""

    permission_classes = [permissions.IsAuthenticated]

    @extend_schema(responses=TransactionDetail)
    def get(self, request: Request, pk: int) -> Response:
        """Show the original entry, current outcomes, counterpart and correction history."""
        order = get_object_or_404(Transaction, pk=pk, user=request.user)
        return Response(TransactionDetail(order).data)

    @extend_schema(parameters=[REVIEWED_VERSION], request=TradeFields, responses=TransactionDetail)
    @transaction.atomic
    def patch(self, request: Request, pk: int) -> Response:
        """Replace only the original reservation or debit, checking all later balances."""
        user = cast(User, request.user)
        order, _ = locked_order(user, pk)
        require_unfilled(order, deleting=False)
        values = corrections(order, request)
        changed = {key: value for key, value in values.items() if getattr(order, key) != value}
        old_day = order.trade_date
        if changed:
            check_review(request, order)
            for key, value in changed.items():
                setattr(order, key, value)
            order.save(update_fields=[*changed, "updated_at"])
            reservation_fields = {
                "trade_date",
                "effective_application_date",
                "shares",
                "venue",
                "status",
            }
            if order.type == Transaction.Type.SELL and reservation_fields.intersection(changed):
                # The old unfilled application only reserved units. Removing it can only
                # release them. Replay the replacement once, in its new venue and date order.
                validate_share_history(load_ledger(user, date.max, asset=order.asset), order)
        since = None
        if order.source == Transaction.Source.SIP or (
            order.type == Transaction.Type.BUY
            and {"trade_date", "fx_rate", "amount", "status"}.intersection(changed)
        ):
            since = min(old_day, order.trade_date)
        elif order.status == Transaction.Status.CONFIRMED:
            # An unfilled redemption never affected the snapshot; the exchange sale does.
            since = order.trade_date
        return Response(TransactionDetail(order, context={"since": since}).data)

    @extend_schema(
        parameters=[
            REVIEWED_VERSION,
            OpenApiParameter(
                "Prefer", location=OpenApiParameter.HEADER, enum=["return=representation"]
            ),
        ],
        request=None,
        responses={204: None, 200: DeletedTransactionSerializer},
    )
    @transaction.atomic
    def delete(self, request: Request, pk: int) -> Response:
        """Remove an erroneous manual application and release its units or cash in transit."""
        order, _ = locked_order(cast(User, request.user), pk)
        require_unfilled(order, deleting=True)
        check_review(request, order)
        pk, day = order.pk, order.trade_date
        order.delete()
        preferences = request.headers.get("Prefer", "").lower().split(",")
        if "return=representation" in (value.strip() for value in preferences):
            # Only a pending purchase has paid cash. Unfilled redemptions reserve
            # available units, which are not part of the frozen daily snapshot.
            ranges = (
                recalculate_ranges(order.user_id, day) if order.type == Transaction.Type.BUY else []
            )
            receipt = DeletedTransactionSerializer(
                {"id": pk, "trade_date": day, "recalculate_ranges": ranges}
            )
            return Response(receipt.data, headers={"Preference-Applied": "return=representation"})
        return Response(status=204)
