"""Keep the identity of a released installment slot across subsequent bookings and corrections."""

from collections import Counter, defaultdict
from datetime import date
from typing import Any, NamedTuple
from uuid import UUID, uuid4

from django.db.models import Exists, OuterRef, Q, QuerySet

from sips.models import SIPPlan, SIPReconciliation, SIPSlotOccupancy
from sips.schedule import DueDeduction, occupied_periods
from transactions.models import Transaction, TransactionStatusChange


def deductions(plan: SIPPlan) -> QuerySet[Transaction]:
    """Limit every slot lookup to actual subscriptions in this user's plan."""
    return plan.transactions.filter(user_id=plan.user_id, source="sip", type="buy", venue="otc")


def confirmed_target_reached(plan: SIPPlan) -> bool:
    """Only actual confirmed deductions finish a count-limited plan."""
    return (
        plan.end_type == SIPPlan.EndType.BY_COUNT
        and plan.end_count is not None
        and deductions(plan).filter(status=Transaction.Status.CONFIRMED).count() >= plan.end_count
    )


def occupied_installments(plan: SIPPlan) -> int:
    """Count real payments occupying a slot, irrespective of current plan lifecycle."""
    return deductions(plan).filter(status__in=["pending", "confirmed"]).count()


def quota_full(plan: SIPPlan) -> bool:
    """Apply the configured target to automatic or unreviewed additions."""
    return (
        plan.end_type == SIPPlan.EndType.BY_COUNT
        and plan.end_count is not None
        and occupied_installments(plan) >= plan.end_count
    )


class Release(NamedTuple):
    """A slot identity and whether the release made room for another scheduled installment."""

    slot: UUID | None = None
    capacity: bool = False


def release_slot(order: Transaction) -> Release:
    """Record the slot even if the plan became count-limited after this payment."""
    if not order.sip_plan_id or (order.source, order.type, order.venue) != ("sip", "buy", "otc"):
        return Release()
    plan = order.sip_plan
    current = SIPSlotOccupancy.objects.filter(transaction=order).first()
    slot = current.slot if current else None
    if current:
        current.delete()
    if plan is None or plan.end_type != SIPPlan.EndType.BY_COUNT or plan.end_count is None:
        return Release(slot, False)
    # The parent transaction still occupies a place until its status change commits.
    # Dropping from 13 to the target of 12 permits no new deduction.
    return Release(slot or uuid4(), occupied_installments(plan) <= plan.end_count)


def occupy(change: TransactionStatusChange, order: Transaction) -> None:
    """Keep the immediate audit link and assign the released slot to its next occupant."""
    if change.quota_slot is None:
        change.quota_slot = uuid4()
    change.replacement = order
    change.save(update_fields=["quota_slot", "replacement"])
    claim(order, change.quota_slot)


def free_releases(plan: SIPPlan) -> QuerySet[TransactionStatusChange]:
    """Find released places without a current payment or a transfer to a new slot."""
    rows = deductions(plan)
    return (
        TransactionStatusChange.objects.filter(
            transaction__in=rows,
            quota_slot__isnull=False,
            replacement__isnull=True,
            released_capacity=True,
            new_status__in=["failed", "voided"],
        )
        .filter(
            ~Exists(
                rows.filter(
                    status__in=["pending", "confirmed"],
                    installment_slot__slot=OuterRef("quota_slot"),
                )
            ),
            ~Exists(plan.slots.filter(slot=OuterRef("quota_slot"), successor__isnull=False)),
        )
        .order_by("occurred_at", "pk")
    )


class HistoricalSlotTakenError(Exception):
    """All the proven places at execution were subsequently claimed by other payments."""


def ordinary_places(
    plan: SIPPlan,
    day: date,
    remaining: dict[date, int],
    released: QuerySet[TransactionStatusChange],
) -> tuple[int, set[UUID]]:
    """Count places available throughout the debit, protecting numbered places used later."""
    slots: set[UUID] = set()
    reserved: set[UUID] = set()
    for slot, booked in released.values_list("quota_slot", "replacement__trade_date"):
        if slot is not None:
            slots.add(slot)
            if booked is not None and booked > day:
                reserved.add(slot)
    if not slots:
        return min(remaining.values()), reserved
    live = dict(plan.slots.filter(slot__in=slots).values_list("transaction_id", "slot"))
    deltas: dict[date, Counter[UUID]] = defaultdict(Counter)
    for tx in plan.transactions.all():
        for start, end, slot in occupied_periods(tx, live.get(tx.pk)):
            if slot is None or slot not in slots:
                continue
            if start > day:
                reserved.add(slot)  # Includes restorations of earlier trades.
            deltas[start][slot] += 1
            if end is not None:
                deltas[end][slot] -= 1
    places = min(remaining.values())
    if reserved:
        # A protected place is either occupied (already charged in the ledger balance)
        # or empty but promised to its later occupant. Ordinary bookings count on all dates.
        paid: Counter[UUID] = Counter()
        for stamp in sorted(deltas.keys() | remaining.keys()):
            paid += deltas.get(stamp, Counter())
            if stamp in remaining:
                places = min(places, remaining[stamp] - len(reserved - paid.keys()))
    return places, reserved


def assign_scheduled_slot(plan: SIPPlan, order: Transaction, due: DueDeduction) -> None:
    """Select only a place that existed at execution and has no later documented occupant."""
    if not due.count_limited:
        if plan.end_type == SIPPlan.EndType.BY_COUNT:
            claim(order, uuid4())
        return
    day = order.trade_date
    eligible = (
        Q(new_status="failed", transaction__failed_on__lte=day)
        | Q(new_status="voided", occurred_at__date__lte=day)
    ) & Q(transaction__trade_date__lte=day)
    released = TransactionStatusChange.objects.filter(
        eligible, transaction__in=deductions(plan), released_capacity=True
    )
    places, taken = ordinary_places(plan, day, due.remaining, released)
    free = free_releases(plan).filter(eligible).exclude(quota_slot__in=taken)
    vacant = free.values("quota_slot").order_by().distinct().count()
    if places > vacant:
        claim(order, uuid4())
        return
    if definite := free.first():
        occupy(definite, order)
        return
    raise HistoricalSlotTakenError


def assign_slot(
    plan: SIPPlan,
    order: Transaction,
    preferred: UUID | None = None,
    *,
    automatic: DueDeduction | None = None,
) -> None:
    """Allocate an actual unused or released slot under the plan lock."""
    if automatic is not None:
        assign_scheduled_slot(plan, order, automatic)
        return
    if plan.end_type != SIPPlan.EndType.BY_COUNT or plan.end_count is None:
        return
    free = free_releases(plan)
    if preferred:
        preferred = slot_successors(plan).get(preferred, preferred)
    release = free.filter(quota_slot=preferred).first() if preferred else None
    if release:
        occupy(release, order)
        return
    if occupied_installments(plan) + free.count() > plan.end_count:
        if release := free.first():
            occupy(release, order)
            assert release.quota_slot is not None
            transfer_vacant_slot(plan, preferred, release.quota_slot)
            return
    restore_or_start_slot(plan, order, preferred)


def restore_or_start_slot(plan: SIPPlan, order: Transaction, former: UUID | None) -> None:
    """Resume the former slot if still vacant; two live debits need distinct identities."""
    if former:
        former = slot_successors(plan).get(former, former)
        if not plan.slots.filter(slot=former, transaction__isnull=False).exists():
            claim(order, former)
            return
    claim(order, uuid4())


def slot_successors(plan: SIPPlan) -> dict[UUID, UUID]:
    """Only an actual move of a debit between slots can establish a successor."""
    pairs = plan.slots.filter(successor__isnull=False).values_list("slot", "successor")
    return {slot: successor for slot, successor in pairs if successor is not None}


def transfer_vacant_slot(plan: SIPPlan, former: UUID | None, target: UUID) -> None:
    """Carry the restored debit's vacant slot and its predecessors through a slot swap."""
    if not former:
        return
    former = slot_successors(plan).get(former, former)
    if former == target or plan.slots.filter(slot=former, transaction__isnull=False).exists():
        return
    # The new real payment owns one place. Old releases and statements must still find it.
    # Keep every transfer one hop from its current destination under the same plan lock.
    plan.slots.filter(successor=former).update(successor=target)
    plan.slots.update_or_create(slot=former, defaults={"successor": target})


def claim(order: Transaction, slot: UUID) -> None:
    """Attach a currently paid deduction to its plan's unique slot."""
    assert order.sip_plan_id is not None
    SIPSlotOccupancy.objects.create(plan_id=order.sip_plan_id, slot=slot, transaction=order)


def verified_slot_partners(plan: SIPPlan, slot: UUID, successors: dict[UUID, UUID]) -> list[int]:
    """Follow explicit two-payment statements through vacant slots to their current paid peers."""
    pairs = SIPReconciliation.objects.filter(
        decision=SIPReconciliation.Decision.BOTH,
        change__transaction__user_id=plan.user_id,
        change__transaction__sip_plan=plan,
        original_slot__isnull=False,
        replacement_slot__isnull=False,
    ).values_list("original_slot", "replacement_slot")
    neighbors: dict[UUID, set[UUID]] = defaultdict(set)
    for left, right in pairs:
        if left is not None and right is not None:
            original = successors.get(left, left)
            replacement = successors.get(right, right)
            neighbors[original].add(replacement)
            neighbors[replacement].add(original)
    if slot not in neighbors:
        return []
    occupants = dict(
        deductions(plan)
        .filter(status__in=["pending", "confirmed"], installment_slot__slot__in=neighbors)
        .values_list("installment_slot__slot", "pk")
    )
    # A live counterpart ends that branch. Only a departed counterpart needs a further
    # trace through its own recorded statements. Independent plan slots have no edge.
    frontier, seen, partners = [slot], {slot}, set()
    while frontier:
        for peer in neighbors[frontier.pop()] - seen:
            seen.add(peer)
            if peer in occupants:
                partners.add(occupants[peer])
            else:
                frontier.append(peer)
    return sorted(partners)


def review_candidates(plan: SIPPlan, change: TransactionStatusChange) -> list[int]:
    """Use the current occupant or the partners proven by earlier payment reviews."""
    if change.quota_slot is None:
        return []
    successors = slot_successors(plan)
    slot = successors.get(change.quota_slot, change.quota_slot)
    occupants = (
        deductions(plan)
        .filter(status__in=["pending", "confirmed"], installment_slot__slot=slot)
        .exclude(pk=change.transaction_id)
    )
    return list(occupants.values_list("pk", flat=True)) or verified_slot_partners(
        plan, slot, successors
    )


def book_deduction(
    plan: SIPPlan, *, automatic: DueDeduction | None = None, **fields: Any
) -> Transaction:
    """Book a checked deduction and its slot together under the owner's and plan's locks."""
    order = Transaction.objects.create(
        user_id=plan.user_id,
        asset_id=plan.asset_id,
        channel_id=plan.channel_id,
        sip_plan=plan,
        source=Transaction.Source.SIP,
        **fields,
    )
    assign_slot(plan, order, automatic=automatic)
    return order
