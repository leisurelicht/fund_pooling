"""Reverse ledger postings and validate the history of every affected holding."""

from collections.abc import Callable
from datetime import date, datetime
from typing import Any

from django.contrib.auth.models import User

from core.errors import ConflictError
from sips.models import SIPPlan
from sips.services.quota import Release, release_slot
from sips.services.reconciliation import Resolution, Review, prepare_restoration, record_resolution
from transactions.domain.applications import starts_pending
from transactions.domain.ledger import first_posting_date, load_ledger
from transactions.domain.ledger_writes import (
    Holding,
    check_share_events,
    holding_key,
    notify_ledger_change,
)
from transactions.models import Transaction, TransactionStatusChange

PENDING, CONFIRMED, VOIDED = (
    Transaction.Status.PENDING,
    Transaction.Status.CONFIRMED,
    Transaction.Status.VOIDED,
)


def transition(order: Transaction, status: str) -> TransactionStatusChange:
    """Retain the original platform facts and record the actual transition atomically."""
    release = release_slot(order) if status == VOIDED else Release()
    change = TransactionStatusChange.objects.create(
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


def void(order: Transaction) -> TransactionStatusChange:
    """Accept finalized facts and applications that have never filled."""
    if order.status == PENDING:
        if not starts_pending(order.venue, order.type) or order.receipts.exists():
            raise ConflictError("已有成交或非场外申请，不能整笔作废，请核对平台结果")
    elif order.status != CONFIRMED:
        raise ConflictError("仅待确认申请或已确认交易可以撤销")
    return transition(order, VOIDED)


def validate_changes(user: User, changed: list[Transaction]) -> None:
    """Validate all share effects, including reservations that never reach a snapshot."""
    if not changed:
        return
    starts: dict[Holding, date] = {}
    for order in changed:
        key = holding_key(order)
        starts[key] = min(starts.get(key, date.max), order.share_history_start)
    check_share_events(load_ledger(user, date.max), starts)


def first_change(orders: list[Transaction]) -> date | None:
    """Suggest only snapshots affected by actual postings on either leg of a change."""
    dates = (first_posting_date(order) for order in orders)
    return min((day for day in dates if day is not None), default=None)


def void_orders(
    ref: Transaction, version: datetime | None
) -> tuple[list[Transaction], date | None]:
    """With book and plan locked, lock both transfer legs in order and reverse only once."""
    rows = Transaction.objects.filter(user_id=ref.user_id).select_for_update().order_by("pk")
    if ref.transfer_group:
        orders = list(rows.filter(transfer_group=ref.transfer_group))
        if sorted(tx.type for tx in orders) != ["transfer_in", "transfer_out"] or any(
            tx.status != ref.status for tx in orders
        ):
            raise ConflictError("找不到本账本的完整转移流水，请核对两侧记录")
    else:
        orders = [rows.get(pk=ref.pk)]
    changed = [] if ref.status == VOIDED else orders
    if changed and version and ref.updated_at != version:
        raise ConflictError("流水状态已更新，请重新打开并核对")
    for order in changed:
        void(order)
    validate_changes(ref.user, changed)
    since = first_change(orders)
    if changed:
        notify_ledger_change(ref.user_id, since)
    return orders, since


def restore_deduction(
    ref: Transaction,
    plan: SIPPlan,
    data: dict[str, Any],
    *,
    build_receipt: Callable[[Transaction, date | None], dict[str, Any]],
) -> dict[str, Any] | Review:
    """Post exactly the reviewed changes under the book and plan locks, or replay a receipt."""
    result = prepare_restoration(ref, plan, data)
    if not isinstance(result, Resolution):
        return result
    if result.replay:
        return build_receipt(result.original, result.original.trade_date)

    changed = []
    swapped = None
    if replacement := result.replacement_to_void:
        swapped = void(replacement)
        changed.append(replacement)
    if result.restore_original:
        transition(result.original, PENDING)
        changed.append(result.original)
    validate_changes(plan.user, changed)
    audit = record_resolution(plan, result, swapped, data)

    # A decision is incomplete without the receipt. Materialize it before releasing
    # the book lock so that failure here also rolls back both status and slot changes.
    since = first_change(changed)
    notify_ledger_change(plan.user_id, since)
    receipt = build_receipt(result.original, since)
    if audit:
        audit.save_receipt(receipt)
    return receipt
