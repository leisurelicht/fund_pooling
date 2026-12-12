"""Void ledger facts together and reconcile an original SIP debit against its real replacement."""

import json
from datetime import date
from typing import Any, cast

from django.contrib.auth.models import User
from django.db import transaction
from django.db.models import Q
from django.shortcuts import get_object_or_404
from drf_spectacular.utils import PolymorphicProxySerializer, extend_schema, extend_schema_field
from rest_framework import permissions, serializers
from rest_framework.exceptions import ValidationError
from rest_framework.renderers import JSONRenderer
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.views import APIView

from portfolio.domain.applications import starts_pending
from portfolio.domain.ledger import load_ledger
from portfolio.domain.ledger_writes import (
    Holding,
    LedgerConflict,
    check_share_events,
    holding_key,
)
from portfolio.domain.sip_quota import (
    Release,
    adopt_legacy_slots,
    assign_slot,
    bind_reviewed_slot,
    deductions,
    occupy,
    quota_full,
    release_slot,
    restore_or_start_slot,
    review_candidates,
    transfer_vacant_slot,
)
from portfolio.models import (
    SIPPlan,
    SIPReconciliation,
    SIPSlotOccupancy,
    SIPStatusChange,
    Transaction,
)
from portfolio.transaction_confirm import (
    ConfirmationRow,
    book_and_plan,
    fingerprint,
    guard_filled_application,
)
from portfolio.transaction_list import TransactionListRowSerializer

PENDING, CONFIRMED, VOIDED = (
    Transaction.Status.PENDING,
    Transaction.Status.CONFIRMED,
    Transaction.Status.VOIDED,
)
DECISIONS = {
    "original_only": SIPReconciliation.Decision.ORIGINAL,
    "replacement_only": SIPReconciliation.Decision.REPLACEMENT,
    "both": SIPReconciliation.Decision.BOTH,
}


class StatusChangeRow(serializers.ModelSerializer[SIPStatusChange]):
    """One actual change to the displayed transaction."""

    class Meta:
        """Expose before and after independently of today's transaction status."""

        model = SIPStatusChange
        fields = ["id", "occurred_at", "previous_status", "new_status"]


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

    status_changes = StatusChangeRow(many=True, read_only=True)
    reconciliations = serializers.SerializerMethodField()
    transfer_partner = serializers.SerializerMethodField()

    class Meta(ConfirmationRow.Meta):
        """Add the audit facts to the read-only detail."""

        fields = [
            *ConfirmationRow.Meta.fields,
            "status_changes",
            "reconciliations",
            "transfer_partner",
        ]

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


class TransactionReceiptView(APIView):
    """Read current facts and history for one owned row."""

    permission_classes = [permissions.IsAuthenticated]

    @extend_schema(responses=TransactionDetail)
    def get(self, request: Request, pk: int) -> Response:
        """Show receipt and correction history."""
        order = get_object_or_404(Transaction, pk=pk, user=request.user)
        return Response(TransactionDetail(order).data)

    patch = extend_schema(exclude=True)(guard_filled_application)
    delete = extend_schema(exclude=True)(guard_filled_application)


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


def transition(order: Transaction, status: str) -> SIPStatusChange:
    """Retain the original platform facts and record the actual transition atomically."""
    release = release_slot(order) if status == VOIDED else Release()
    change = SIPStatusChange.objects.create(
        transaction=order,
        previous_status=order.status,
        new_status=status,
        quota_slot=release.slot,
        released_capacity=release.capacity,
    )
    order.status = status
    if status == PENDING:
        order.confirm_date = None
    order.save(update_fields=["updated_at", "status", "confirm_date"])
    return change


def void(order: Transaction) -> SIPStatusChange:
    """Accept finalized facts and applications that have never filled."""
    if order.status == PENDING:
        if not starts_pending(order.venue, order.type) or order.receipts.exists():
            raise LedgerConflict("已有成交或非场外申请，不能整笔作废，请核对平台结果")
    elif order.status != CONFIRMED:
        raise LedgerConflict("仅待确认申请或已确认交易可以撤销")
    return transition(order, VOIDED)


def validate_changes(user: User, changed: list[Transaction]) -> date | None:
    """Check each affected holding through its last event and suggest the first changed day."""
    if not changed:
        return None
    starts: dict[Holding, date] = {}
    for order in changed:
        key = holding_key(order)
        starts[key] = min(starts.get(key, date.max), order.share_history_start)
    check_share_events(load_ledger(user, date.max), starts)
    return min(starts.values())


class TransactionVoidView(APIView):
    """Void one transaction or both legs in ledger lock order."""

    permission_classes = [permissions.IsAuthenticated]

    @extend_schema(
        request=VoidInput,
        responses=PolymorphicProxySerializer(
            component_name="VoidResult",
            serializers=[ConfirmationRow, ConfirmationRow(many=True)],
            resource_type_field_name=None,
            many=False,
        ),
    )
    @transaction.atomic
    def post(self, request: Request, pk: int) -> Response:
        """Check and commit both legs even when entered via the earlier voided side."""
        user = cast(User, request.user)
        ref, _ = book_and_plan(user, pk)
        form = VoidInput(data=request.data)
        form.is_valid(raise_exception=True)
        rows = Transaction.objects.filter(user=user).select_for_update().order_by("pk")
        if ref.transfer_group:
            orders = list(rows.filter(transfer_group=ref.transfer_group))
            if sorted(tx.type for tx in orders) != ["transfer_in", "transfer_out"]:
                raise LedgerConflict("找不到本账本的完整转移流水，请核对两侧记录")
        else:
            orders = [rows.get(pk=pk)]
        changed = [order for order in orders if order.status != VOIDED]
        version = form.validated_data.get("version")
        if changed and version and ref.updated_at != version:
            raise LedgerConflict("流水状态已更新，请重新打开并核对")
        for order in changed:
            void(order)
        since = validate_changes(user, changed) or min(tx.share_history_start for tx in orders)
        result = ConfirmationRow(orders, many=True, context={"since": since}).data
        return Response(result if ref.transfer_group else result[0])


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


def review(
    original: Transaction, candidates: list[Transaction], detail: str, *, eligible: bool
) -> Response:
    """Return fresh typed rows for a new review without writing any successful operation."""
    return Response(
        {
            "detail": detail,
            "original": TransactionListRowSerializer(original).data,
            "replacement": TransactionListRowSerializer(candidates[0]).data
            if len(candidates) == 1
            else None,
            "candidates": TransactionListRowSerializer(candidates, many=True).data
            if len(candidates) > 1
            else [],
            "can_reconcile": eligible,
        },
        status=409,
    )


def apply_decision(
    plan: SIPPlan,
    original: Transaction,
    replacement: Transaction,
    change: SIPStatusChange,
    data: dict[str, Any],
) -> Response:
    """Apply one statement and store its exact response under the reviewed operation and key."""
    decision = DECISIONS[data["decision"]]
    changed = []
    bind_reviewed_slot(change, replacement)
    if decision != SIPReconciliation.Decision.REPLACEMENT:
        swapped = void(replacement) if decision == SIPReconciliation.Decision.ORIGINAL else None
        transition(original, PENDING)
        changed.append(original)
        if swapped:
            occupy(swapped, original)
            assert swapped.quota_slot is not None
            transfer_vacant_slot(plan, change.quota_slot, swapped.quota_slot)
            changed.append(replacement)
        else:
            restore_or_start_slot(plan, original, change.quota_slot)
    since = validate_changes(plan.user, changed)
    slots = dict(
        SIPSlotOccupancy.objects.filter(transaction__in=[original, replacement]).values_list(
            "transaction_id", "slot"
        )
    )
    audit = SIPReconciliation.objects.create(
        change=change,
        decision=decision,
        reviewed_replacement=replacement,
        original_slot=slots.get(original.pk),
        replacement_slot=slots.get(replacement.pk),
        client_request_id=data["client_request_id"],
        request_fingerprint=fingerprint(data),
    )
    result = ConfirmationRow(original, context={"since": since}).data
    audit.result = json.loads(JSONRenderer().render(result))
    audit.save(update_fields=["result"])
    return Response(result)


def previous_restore(
    original: Transaction,
    candidates: list[Transaction],
    change: SIPStatusChange,
    data: dict[str, Any],
) -> Response | None:
    """Match a completed plain restore without reactivating a newer void cycle."""
    latest = original.latest_status_change()
    if not latest:
        raise LedgerConflict("找不到可核实的作废记录")
    if latest.pk != change.pk:
        later = original.status_changes.filter(pk__gt=change.pk)
        restored = later.filter(previous_status=VOIDED, new_status=PENDING).exists()
        if not restored or later.filter(new_status=VOIDED).exists() or "decision" in data:
            return review(original, candidates, "原笔操作已更新，请重新查看流水", eligible=False)
        return Response(ConfirmationRow(original, context={"since": original.trade_date}).data)
    if original.restorable_void_id() != change.pk:
        return review(
            original, candidates, "该作废记录已核对或不能恢复，请查看操作历史", eligible=False
        )
    return None


def restore_original(
    original: Transaction,
    candidates: list[Transaction],
    plan: SIPPlan,
    change: SIPStatusChange,
    data: dict[str, Any],
) -> Response:
    """Resolve the latest void only; guard exact retries before mutable status/version checks."""
    previous = previous_restore(original, candidates, change, data)
    if previous is not None:
        return previous
    busy = quota_full(plan)
    eligible = busy and bool(candidates)
    replacement = next((row for row in candidates if row.pk == data.get("replacement_id")), None)
    if "decision" in data:
        if not replacement or (
            data["original_version"] != original.updated_at
            or data["replacement_version"] != replacement.updated_at
            or not eligible
        ):
            if not candidates:
                known = Q(pk=change.replacement_id)
                if change.quota_slot:
                    known |= Q(replaced_changes__quota_slot=change.quota_slot)
                candidates = list(
                    deductions(plan)
                    .filter(
                        known,
                        pk=data["replacement_id"],
                    )
                    .distinct()
                )
            return review(
                original, candidates, "流水或计划名额已变更，请重新核对", eligible=eligible
            )
        adopt_legacy_slots(plan)
        change.refresh_from_db()
        return apply_decision(plan, original, replacement, change, data)
    if busy:
        message = (
            "本次恢复将超过目标期数，请重新核对此前已登记的两笔实扣"
            if not change.released_capacity and candidates
            else "计划名额已满，请核对原笔与补位扣款"
        )
        return review(original, candidates, message, eligible=eligible)
    adopt_legacy_slots(plan)
    transition(original, PENDING)
    assign_slot(plan, original, preferred=change.quota_slot)
    since = validate_changes(plan.user, [original])
    return Response(ConfirmationRow(original, context={"since": since}).data)


class TransactionRestoreView(APIView):
    """Restore a verified original deduction or submit a versioned two-row reconciliation."""

    permission_classes = [permissions.IsAuthenticated]

    @extend_schema(request=RestoreInput, responses={200: ConfirmationRow, 409: RestoreConflict})
    @transaction.atomic
    def post(self, request: Request, pk: int) -> Response:
        """Lock only verified owner/plan rows, and always lock them in primary-key order."""
        user = cast(User, request.user)
        ref, plan = book_and_plan(user, pk)
        if plan is None or (ref.venue, ref.source, ref.type) != ("otc", "sip", "buy"):
            raise LedgerConflict("仅可恢复待确认时作废的定投买入")
        form = RestoreInput(data=request.data)
        form.is_valid(raise_exception=True)
        data = form.validated_data
        change = get_object_or_404(
            SIPStatusChange,
            transaction=ref,
            pk=data["void_id"],
            previous_status=PENDING,
            new_status=VOIDED,
        )
        ids = review_candidates(plan, change)
        locked = list(deductions(plan).select_for_update().filter(pk__in=[pk, *ids]).order_by("pk"))
        original = next(order for order in locked if order.pk == pk)
        candidates = [order for order in locked if order.pk != pk]
        if key := data.get("client_request_id"):
            prior = SIPReconciliation.objects.filter(
                change__transaction__user=user, client_request_id=key
            ).first()
            if prior:
                if prior.change_id == change.pk and prior.request_fingerprint == fingerprint(data):
                    return Response(prior.result)
                raise LedgerConflict("该核对幂等键已用于其他扣款结果")
        return restore_original(original, candidates, plan, change, data)
