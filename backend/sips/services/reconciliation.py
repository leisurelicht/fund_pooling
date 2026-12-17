"""Reconcile a voided debit with a later occupant of its slot under one ledger lock."""

from dataclasses import dataclass
from typing import Any

from django.db.models import Q

from core.errors import ConflictError, MissingRecordError
from core.idempotency import fingerprint
from sips.models import SIPPlan, SIPReconciliation, SIPSlotOccupancy
from sips.queries import deductions
from sips.services.quota import (
    assign_slot,
    occupy,
    quota_full,
    restore_or_start_slot,
    review_candidates,
    transfer_vacant_slot,
)
from transactions.models import Transaction, TransactionStatusChange

PENDING, VOIDED = Transaction.Status.PENDING, Transaction.Status.VOIDED

DECISIONS = {
    "original_only": SIPReconciliation.Decision.ORIGINAL,
    "replacement_only": SIPReconciliation.Decision.REPLACEMENT,
    "both": SIPReconciliation.Decision.BOTH,
}


@dataclass(frozen=True)
class Review:
    """Fresh ledger facts for a review that has not changed either payment."""

    detail: str
    original: Transaction
    replacement: Transaction | None
    candidates: list[Transaction]
    can_reconcile: bool


@dataclass(frozen=True)
class Resolution:
    """A verified statement. Only the ledger service may post its status changes."""

    original: Transaction
    change: TransactionStatusChange
    replacement: Transaction | None = None
    decision: SIPReconciliation.Decision | None = None
    replay: bool = False

    @property
    def restore_original(self) -> bool:
        """A replacement-only statement leaves the original void intact."""
        return not self.replay and self.decision != SIPReconciliation.Decision.REPLACEMENT

    @property
    def replacement_to_void(self) -> Transaction | None:
        """Only a statement explicitly rejecting the reviewed replacement can reverse it."""
        return self.replacement if self.decision == SIPReconciliation.Decision.ORIGINAL else None


def review(
    original: Transaction, candidates: list[Transaction], detail: str, *, eligible: bool
) -> Review:
    """Offer one replacement directly, or require an explicit choice among several."""
    return Review(
        detail,
        original,
        candidates[0] if len(candidates) == 1 else None,
        candidates if len(candidates) > 1 else [],
        eligible,
    )


def record_resolution(
    plan: SIPPlan,
    resolution: Resolution,
    swapped: TransactionStatusChange | None,
    data: dict[str, Any],
) -> SIPReconciliation | None:
    """Assign slots and persist the reviewed decision after the ledger accepted both rows."""
    original, change, replacement = resolution.original, resolution.change, resolution.replacement
    if replacement is None:
        assign_slot(plan, original, preferred=change.quota_slot)
        return None
    assert resolution.decision is not None
    if swapped:
        occupy(swapped, original)
        assert swapped.quota_slot is not None
        transfer_vacant_slot(plan, change.quota_slot, swapped.quota_slot)
    elif resolution.restore_original:
        restore_or_start_slot(plan, original, change.quota_slot)

    slots = dict(
        SIPSlotOccupancy.objects.filter(transaction__in=[original, replacement]).values_list(
            "transaction_id", "slot"
        )
    )
    return SIPReconciliation.objects.create(
        change=change,
        decision=resolution.decision,
        reviewed_replacement=replacement,
        original_slot=slots.get(original.pk),
        replacement_slot=slots.get(replacement.pk),
        client_request_id=data["client_request_id"],
        request_fingerprint=fingerprint(data),
    )


def previous_restore(
    original: Transaction,
    candidates: list[Transaction],
    change: TransactionStatusChange,
    data: dict[str, Any],
) -> Resolution | Review | None:
    """Match a completed plain restore without reactivating a newer void cycle."""
    latest = original.latest_status_change()
    if not latest:
        raise ConflictError("找不到可核实的作废记录")
    if latest.pk != change.pk:
        later = original.status_changes.filter(pk__gt=change.pk)
        restored = later.filter(previous_status=VOIDED, new_status=PENDING).exists()
        if not restored or later.filter(new_status=VOIDED).exists() or "decision" in data:
            return review(original, candidates, "原笔操作已更新，请重新查看流水", eligible=False)
        return Resolution(original, change, replay=True)
    if original.restorable_void_id() != change.pk:
        return review(
            original, candidates, "该作废记录已核对或不能恢复，请查看操作历史", eligible=False
        )
    return None


def verify_statement(
    original: Transaction,
    candidates: list[Transaction],
    plan: SIPPlan,
    change: TransactionStatusChange,
    data: dict[str, Any],
) -> Resolution | Review:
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
        return Resolution(original, change, replacement, DECISIONS[data["decision"]])
    if busy:
        message = (
            "本次恢复将超过目标期数，请重新核对此前已登记的两笔实扣"
            if not change.released_capacity and candidates
            else "计划名额已满，请核对原笔与补位扣款"
        )
        return review(original, candidates, message, eligible=eligible)
    return Resolution(original, change)


def restoration_plan(ref: Transaction, plan: SIPPlan | None) -> SIPPlan:
    """Require an actual plan-linked subscription before interpreting any review."""
    if plan is None or (ref.venue, ref.source, ref.type) != ("otc", "sip", "buy"):
        raise ConflictError("仅可恢复待确认时作废的定投买入")
    return plan


def prepare_restoration(
    ref: Transaction,
    plan: SIPPlan,
    data: dict[str, Any],
) -> Resolution | Review | dict[str, Any]:
    """Lock only verified deductions in primary-key order and replay before version checks."""
    try:
        change = TransactionStatusChange.objects.get(
            transaction=ref, pk=data["void_id"], previous_status=PENDING, new_status=VOIDED
        )
    except TransactionStatusChange.DoesNotExist as exc:
        raise MissingRecordError("找不到该笔扣款的作废记录") from exc
    pk = ref.pk
    ids = review_candidates(plan, change)
    locked = list(
        deductions(plan).select_for_update(of=("self",)).filter(pk__in=[pk, *ids]).order_by("pk")
    )
    original = next(order for order in locked if order.pk == pk)
    candidates = [order for order in locked if order.pk != pk]
    if key := data.get("client_request_id"):
        prior = SIPReconciliation.objects.filter(
            change__transaction__user_id=ref.user_id, client_request_id=key
        ).first()
        if prior:
            if prior.change_id == change.pk and prior.request_fingerprint == fingerprint(data):
                return prior.result
            raise ConflictError("该核对幂等键已用于其他扣款结果")
    return verify_statement(original, candidates, plan, change, data)
