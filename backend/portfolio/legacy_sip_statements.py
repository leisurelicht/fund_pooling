"""Convert 0008 statement evidence using the ORM models supplied by migration 0009 or an import."""

from __future__ import annotations

from datetime import datetime
from typing import TYPE_CHECKING
from uuid import UUID, uuid4

from django.db.models import Q, QuerySet

if TYPE_CHECKING:
    from portfolio.models import SIPReconciliation, SIPSlotOccupancy, SIPStatusChange, Transaction


def next_occupancy_change(order: Transaction, when: datetime) -> SIPStatusChange | None:
    """The first activation or departure following an already dated statement."""
    return (
        order.status_changes.filter(occurred_at__gt=when)
        .filter(Q(new_status__in=["voided", "failed"]) | Q(previous_status="voided"))
        .order_by("occurred_at", "pk")
        .first()
    )


def statement_counterpart(
    rows: QuerySet[Transaction], statement: SIPReconciliation
) -> Transaction | None:
    """Trace recorded replacements to the payment present on the old statement's date."""
    if statement.reviewed_replacement_id is not None:
        return rows.filter(pk=statement.reviewed_replacement_id).first()
    change = statement.change
    while change.replacement_id:
        other = rows.filter(pk=change.replacement_id, created_at__lte=statement.occurred_at).first()
        if other is None:
            return None
        departure = (
            other.status_changes.filter(
                Q(occurred_at__gt=change.occurred_at)
                | Q(occurred_at=change.occurred_at, pk__gt=change.pk),
                occurred_at__lte=statement.occurred_at,
                new_status__in=["voided", "failed"],
            )
            .order_by("occurred_at", "pk")
            .first()
        )
        if departure is None:
            return other
        change = departure
    return None


def recorded_activation(
    rows: QuerySet[Transaction], change: SIPStatusChange
) -> tuple[Transaction, datetime] | None:
    """Find a documented replacement's booking or restore after the recorded departure."""
    if change.replacement_id is None:
        return None
    other = rows.filter(pk=change.replacement_id).first()
    if other is None:
        return None
    if other.created_at > change.occurred_at:
        return other, other.created_at
    previous = (
        other.status_changes.filter(occurred_at__lte=change.occurred_at)
        .order_by("-occurred_at", "-pk")
        .first()
    )
    if previous and previous.new_status == "voided":
        activation = next_occupancy_change(other, change.occurred_at)
        if activation and activation.new_status == "pending":
            return other, activation.occurred_at
    return None


def paid_period(
    rows: QuerySet[Transaction], order: Transaction, when: datetime
) -> tuple[Transaction, UUID | None] | None:
    """Locate a dated paid period using recorded successors, irrespective of later reactivation."""
    if order.created_at > when:
        return None
    departure = next_occupancy_change(order, when)
    while departure:
        if departure.new_status not in ("voided", "failed"):
            return None
        if departure.quota_slot:
            return order, departure.quota_slot
        successor = recorded_activation(rows, departure)
        if successor is None:
            return None
        order, when = successor
        departure = next_occupancy_change(order, when)
    return (order, None) if order.status in ("pending", "confirmed") else None


def statement_slot(
    rows: QuerySet[Transaction],
    order: Transaction,
    when: datetime,
    slots: QuerySet[SIPSlotOccupancy],
) -> UUID | None:
    """Number the proven current holder without borrowing a later independent restoration."""
    paid = paid_period(rows, order, when)
    if paid is None:
        return None
    order, numbered = paid
    if numbered:
        return numbered
    assert order.sip_plan_id is not None
    current, _ = slots.get_or_create(
        transaction_id=order.pk, defaults={"plan_id": order.sip_plan_id, "slot": uuid4()}
    )
    return current.slot


def adopt_verified_statements(
    rows: QuerySet[Transaction],
    statements: QuerySet[SIPReconciliation],
    slots: QuerySet[SIPSlotOccupancy],
) -> None:
    """Give each independently paid side of an old BOTH statement its own proven slot."""
    statements = statements.filter(
        Q(original_slot__isnull=True) | Q(replacement_slot__isnull=True),
        Q(reviewed_replacement__in=rows) | Q(change__replacement__in=rows),
        change__transaction__in=rows,
        decision="both",
    ).select_related("change__transaction")
    for statement in statements:
        original, other = statement.change.transaction, statement_counterpart(rows, statement)
        if other is None or other.pk == original.pk:
            continue
        left = statement_slot(rows, original, statement.occurred_at, slots)
        right = statement_slot(rows, other, statement.occurred_at, slots)
        if left and right and left != right:
            statement.original_slot, statement.replacement_slot = left, right
            statement.reviewed_replacement = other
            statement.save(
                update_fields=["original_slot", "replacement_slot", "reviewed_replacement"]
            )
