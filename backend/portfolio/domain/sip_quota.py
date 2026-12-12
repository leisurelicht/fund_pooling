"""Keep the identity of a released installment slot across subsequent bookings and corrections."""

from collections import Counter, defaultdict
from datetime import date, datetime
from typing import Any, NamedTuple
from uuid import UUID, uuid4

from django.db.models import Exists, Max, OuterRef, Q, QuerySet, Subquery
from django.utils import timezone

from portfolio.domain.sips import DueDeduction, occupied_periods
from portfolio.legacy_sip_statements import (
    adopt_verified_statements,
    paid_period,
    statement_counterpart,
)
from portfolio.models import (
    SIPPlan,
    SIPReconciliation,
    SIPSlotOccupancy,
    SIPStatusChange,
    Transaction,
)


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
    """Freeze the slot at release, including a first release of an older unnumbered debit."""
    if not order.sip_plan_id or (order.source, order.type, order.venue) != ("sip", "buy", "otc"):
        return Release()
    plan = order.sip_plan
    if plan:
        adopt_legacy_slots(plan)
    current = SIPSlotOccupancy.objects.filter(transaction=order).first()
    slot = current.slot if current else None
    if current:
        current.delete()
    if plan is None or plan.end_type != SIPPlan.EndType.BY_COUNT or plan.end_count is None:
        return Release(slot, False)
    # The parent transaction still occupies a place until its status change commits.
    # Dropping from 13 to the target of 12 permits no new deduction.
    return Release(slot or uuid4(), occupied_installments(plan) <= plan.end_count)


def occupy(change: SIPStatusChange, order: Transaction) -> None:
    """Keep the immediate audit link and assign the released slot to its next occupant."""
    if change.quota_slot is None:
        change.quota_slot = uuid4()
    change.replacement = order
    change.save(update_fields=["quota_slot", "replacement"])
    claim(order, change.quota_slot)


def bind_reviewed_slot(change: SIPStatusChange, order: Transaction) -> None:
    """Record an explicitly identified legacy occupant without replacing the original audit edge."""
    current = SIPSlotOccupancy.objects.filter(transaction=order).first()
    if current:
        if change.legacy_slot_options is not None and change.replacement_id is None:
            change.quota_slot, change.replacement = current.slot, order
            change.save(update_fields=["quota_slot", "replacement"])
        return
    if not change.released_capacity:
        # This place was removed above the target. A surviving paid peer already held a
        # different place, even when the pre-upgrade book did not number either of them.
        claim(order, uuid4())
        return
    if change.replacement_id in (None, order.pk):
        occupy(change, order)
        return
    if change.quota_slot is None:
        change.quota_slot = uuid4()
        change.save(update_fields=["quota_slot"])
    claim(order, change.quota_slot)


def free_releases(plan: SIPPlan) -> QuerySet[SIPStatusChange]:
    """Read definite unconsumed releases; imported possibilities are kept separately."""
    rows = deductions(plan)
    return (
        SIPStatusChange.objects.filter(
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


def legacy_live_periods(plan: SIPPlan) -> dict[int, datetime]:
    """Identify the current period of occupancy of each as-yet untracked legacy deduction."""
    rows = deductions(plan)
    active = rows.filter(status__in=["pending", "confirmed"], installment_slot__isnull=True)
    periods = active.annotate(
        restored=Max("status_changes__occurred_at", filter=Q(status_changes__new_status="pending")),
        released=Max(
            "status_changes__occurred_at",
            filter=Q(status_changes__new_status__in=["voided", "failed"]),
        ),
    ).values_list("pk", "created_at", "restored", "released")
    # A link recorded before B last left its slot cannot disqualify B's later restoration.
    linked = dict(
        SIPStatusChange.objects.filter(
            transaction__in=rows,
            replacement__in=active,
        )
        .values("replacement_id")
        .annotate(last=Max("occurred_at"))
        .values_list("replacement_id", "last")
    )
    return {
        pk: restored or created
        for pk, created, restored, released in periods
        if pk not in linked or (released is not None and linked[pk] < released)
    }


def adopt_legacy_slots(plan: SIPPlan) -> None:
    """Before changing occupancy, freeze legacy evidence against the plan's pre-write facts."""
    if plan.end_type != SIPPlan.EndType.BY_COUNT or plan.end_count is None:
        return
    adopt_verified_statements(deductions(plan), SIPReconciliation.objects.all(), plan.slots.all())
    adopt_unlinked_releases(plan)


def adopt_unlinked_releases(plan: SIPPlan) -> None:
    """Capture possible replacements of an open pre-upgrade void with no recorded link."""
    assert plan.end_count is not None
    rows = deductions(plan)
    history = SIPStatusChange.objects.filter(transaction__in=rows)
    latest = history.filter(transaction_id=OuterRef("transaction_id")).order_by(
        "-occurred_at", "-pk"
    )
    releases = list(
        history.filter(
            pk=Subquery(latest.values("pk")[:1]),
            transaction__status="voided",
            previous_status="pending",
            new_status="voided",
            replacement__isnull=True,
            quota_slot__isnull=True,
            legacy_slot_options__isnull=True,
            reconciliation__isnull=True,
        )
    )
    if not releases:
        return
    periods = legacy_live_periods(plan)
    active = rows.filter(status__in=["pending", "confirmed"])
    new_slots = {
        pk: uuid4()
        for pk in active.filter(installment_slot__isnull=True).values_list("pk", flat=True)
    }
    # A full old plan has no vacant slot to offer a future payment. Where the old facts
    # permit a vacancy, the first new debit can only use a place actually free at adoption.
    spare = (
        plan.end_count
        - active.count()
        - free_releases(plan).count()
        - plan.slots.filter(transaction__isnull=True, successor__isnull=True).count()
    )
    vacancies = [uuid4() for _ in range(min(len(releases), max(0, spare)))]
    SIPSlotOccupancy.objects.bulk_create(
        [
            *(
                SIPSlotOccupancy(plan=plan, transaction_id=pk, slot=slot)
                for pk, slot in new_slots.items()
            ),
            *(SIPSlotOccupancy(plan=plan, slot=slot) for slot in vacancies),
        ]
    )
    for release in releases:
        possible = [
            new_slots[pk]
            for pk, occupied_at in periods.items()
            if occupied_at > release.occurred_at
        ]
        release.legacy_slot_options = [str(slot) for slot in [*possible, *vacancies]]
    SIPStatusChange.objects.bulk_update(releases, ["legacy_slot_options"])


class HistoricalSlotTakenError(Exception):
    """All the proven places at execution were subsequently claimed by other payments."""


def scheduled_legacy_vacancies(
    plan: SIPPlan, day: date
) -> tuple[dict[UUID, list[SIPStatusChange]], list[SIPStatusChange]]:
    """Separate possible old owners of an empty place by their verifiable release dates."""
    empty = set(
        plan.slots.filter(transaction__isnull=True, successor__isnull=True).values_list(
            "slot", flat=True
        )
    )
    owners: dict[UUID, list[SIPStatusChange]] = defaultdict(list)
    later: list[SIPStatusChange] = []
    if not empty:
        return owners, later
    latest = SIPStatusChange.objects.filter(transaction_id=OuterRef("transaction_id")).order_by(
        "-occurred_at", "-pk"
    )
    legacy = SIPStatusChange.objects.filter(
        pk=Subquery(latest.values("pk")[:1]),
        transaction__in=deductions(plan),
        transaction__status="voided",
        new_status="voided",
        released_capacity=True,
        quota_slot__isnull=True,
        replacement__isnull=True,
        legacy_slot_options__isnull=False,
    ).select_related("transaction")
    for release in legacy:
        if max(timezone.localdate(release.occurred_at), release.transaction.trade_date) > day:
            later.append(release)
            continue
        for raw in legacy_slot_options(plan, release):
            slot = UUID(raw)
            if slot in empty:
                owners[slot].append(release)
    return owners, later


def ordinary_places(
    plan: SIPPlan, day: date, remaining: dict[date, int], released: QuerySet[SIPStatusChange]
) -> tuple[int, set[UUID]]:
    """Count places available throughout the debit, protecting numbered places used later."""
    slots: set[UUID] = set()
    reserved: set[UUID] = set()
    for slot, booked in released.values_list("quota_slot", "replacement__trade_date"):
        if slot is not None:
            slots.add(slot)
            # Explicit old links may predate per-transaction slot identities.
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
    released = SIPStatusChange.objects.filter(
        eligible, transaction__in=deductions(plan), released_capacity=True
    )
    places, taken = ordinary_places(plan, day, due.remaining, released)
    free = free_releases(plan).filter(eligible).exclude(quota_slot__in=taken)
    owners, later = scheduled_legacy_vacancies(plan, day)
    # A single unnumbered legacy release can list several possible places. It still
    # contributes at most one vacancy. A slot already reserved after this day is counted once.
    legacy_count = min(len(owners), len({r.pk for choices in owners.values() for r in choices}))
    vacant = free.values("quota_slot").order_by().distinct().count() + legacy_count
    if places > vacant:
        claim(order, uuid4())
        return
    if owners:
        slot = min(owners)
        possibilities = owners[slot]
        if (
            len(possibilities) == 1
            and {UUID(raw) for raw in possibilities[0].legacy_slot_options or []} <= owners.keys()
        ):
            release = possibilities[0]
            release.quota_slot = slot
            occupy(release, order)
        else:
            claim(order, slot)  # keep genuine earlier ambiguity for the statement review
        # This debit predates those releases, so it is not a possible replacement for them.
        for future in later:
            options = future.legacy_slot_options or []
            if str(slot) in options:
                future.legacy_slot_options = [raw for raw in options if raw != str(slot)]
                future.save(update_fields=["legacy_slot_options"])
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
    vacancies = plan.slots.filter(transaction__isnull=True, successor__isnull=True)
    if preferred:
        preferred = slot_successors(plan).get(preferred, preferred)
    release = free.filter(quota_slot=preferred).first() if preferred else None
    if release:
        occupy(release, order)
        return
    if occupied_installments(plan) + free.count() + vacancies.count() > plan.end_count:
        if vacancy := vacancies.order_by("slot").first():
            vacancy.transaction = order
            vacancy.save(update_fields=["transaction"])
            transfer_vacant_slot(plan, preferred, vacancy.slot)
            return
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
    vacancies = SIPSlotOccupancy.objects.filter(
        plan_id=order.sip_plan_id, slot=slot, successor__isnull=True, transaction__isnull=True
    )
    if not vacancies.update(transaction=order):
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


def legacy_verified_partners(plan: SIPPlan, change: SIPStatusChange) -> list[int]:
    """Find pre-upgrade statement partners in the original debit's own occupancy period."""
    order = change.transaction
    statements = SIPReconciliation.objects.filter(
        Q(original_slot__isnull=True) | Q(replacement_slot__isnull=True),
        change__transaction__in=deductions(plan),
        decision=SIPReconciliation.Decision.BOTH,
        occurred_at__lte=change.occurred_at,
    ).select_related("change__transaction")
    # Only statements about this period of occupancy can justify a new over-target review.
    activation = (
        order.status_changes.filter(new_status="pending", occurred_at__lte=change.occurred_at)
        .order_by("-occurred_at", "-pk")
        .first()
    )
    if activation:
        statements = statements.filter(occurred_at__gte=activation.occurred_at)
    rows = deductions(plan).exclude(pk=order.pk)
    active = rows.filter(status__in=["pending", "confirmed"])
    partners: set[int] = set()
    for statement in statements:
        other = statement_counterpart(deductions(plan), statement)
        if other is None:
            continue
        original = statement.change.transaction
        if order.pk not in (original.pk, other.pk):
            continue
        partner = other if order.pk == original.pk else original
        paid = paid_period(deductions(plan), partner, statement.occurred_at)
        if paid is None:
            continue
        current, slot = paid
        if slot:
            slot = slot_successors(plan).get(slot, slot)
            partners.update(active.filter(installment_slot__slot=slot).values_list("pk", flat=True))
        elif current.pk != order.pk:
            partners.add(current.pk)
    return sorted(partners)


def legacy_slot_options(plan: SIPPlan, change: SIPStatusChange) -> set[str]:
    """Two original debits held at the same time cannot claim the same historical slot."""
    options = set(change.legacy_slot_options or [])
    reviewed = (
        SIPStatusChange.objects.filter(
            transaction__in=deductions(plan),
            quota_slot__in=options,
            legacy_slot_options__isnull=False,
            reconciliation__isnull=False,
        )
        .exclude(pk=change.pk)
        .select_related("transaction")
    )
    start = occupancy_start(change)
    for other in reviewed:
        if max(start, occupancy_start(other)) < min(change.occurred_at, other.occurred_at):
            options.discard(str(other.quota_slot))
    return options


def occupancy_start(change: SIPStatusChange) -> datetime:
    """Start of the original unit of occupancy, including its last documented restoration."""
    restored = (
        change.transaction.status_changes.filter(
            previous_status="voided",
            new_status="pending",
            occurred_at__lte=change.occurred_at,
        )
        .order_by("-occurred_at", "-pk")
        .values_list("occurred_at", flat=True)
        .first()
    )
    return restored or change.transaction.created_at


def review_candidates(plan: SIPPlan, change: SIPStatusChange) -> list[int]:
    """Prefer the proven occupant; legacy candidates require a dated entry or restore."""
    rows = deductions(plan).exclude(pk=change.transaction_id)
    active = rows.filter(status__in=["pending", "confirmed"])
    while change.replacement_id and change.quota_slot is None:
        direct = rows.filter(pk=change.replacement_id).first()
        if direct is None:
            return []
        # An older explicit A → B link can lead into a newer recorded release by B.
        # The increasing event key prevents a cycle even for an imported reciprocal link.
        later = (
            direct.status_changes.filter(
                Q(occurred_at__gt=change.occurred_at)
                | Q(occurred_at=change.occurred_at, pk__gt=change.pk),
                new_status__in=["voided", "failed"],
            )
            .order_by("occurred_at", "pk")
            .first()
        )
        if later is None:
            if direct.status in ("pending", "confirmed"):
                return [direct.pk]
            break
        change = later
    if change.quota_slot:
        successors = slot_successors(plan)
        slot = successors.get(change.quota_slot, change.quota_slot)
        occupants = list(active.filter(installment_slot__slot=slot).values_list("pk", flat=True))
        if candidates := occupants or verified_slot_partners(plan, slot, successors):
            return candidates
    if not change.released_capacity:
        return legacy_verified_partners(plan, change)
    if change.legacy_slot_options is not None:
        successors = slot_successors(plan)
        options = {UUID(value) for value in legacy_slot_options(plan, change)}
        return list(
            active.filter(installment_slot__slot__in={successors.get(s, s) for s in options})
            .order_by("pk")
            .values_list("pk", flat=True)
        )
    # A conflict preview does not write migration or reconciliation state. Accepted writes
    # freeze exactly this evidence before a new booking or release can change it.
    periods = {} if change.quota_slot else legacy_live_periods(plan)
    return sorted(pk for pk, since in periods.items() if since > change.occurred_at)


def book_deduction(
    plan: SIPPlan, *, automatic: DueDeduction | None = None, **fields: Any
) -> Transaction:
    """Book a checked deduction and its slot together under the owner's and plan's locks."""
    adopt_legacy_slots(plan)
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
