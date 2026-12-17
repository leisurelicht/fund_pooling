"""从账本扣款和状态历史重建每个日期的名额占用。"""

from bisect import bisect_right
from collections import Counter
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from operator import itemgetter
from uuid import UUID

from django.utils import timezone

from sips.models import SIPPlan
from transactions.domain.applications import expected_confirm_date
from transactions.models import Transaction


def occupied_periods(
    tx: Transaction, current_slot: UUID | None = None
) -> Iterator[tuple[date, date | None, UUID | None]]:
    """Actual occupancy intervals [debit/restore, release), optionally with their slot identity."""
    start: date | None = tx.trade_date
    for change in sorted(tx.status_changes.all(), key=lambda event: (event.occurred_at, event.pk)):
        if change.new_status in (Transaction.Status.FAILED, Transaction.Status.VOIDED):
            if start is not None:
                end = (
                    tx.failed_on
                    if change.new_status == Transaction.Status.FAILED
                    else max(tx.trade_date, timezone.localdate(change.occurred_at))
                )
                # A platform outcome can be dated before a later bookkeeping restore.
                yield start, max(start, end) if end is not None else None, change.quota_slot
                start = None
        elif start is None:
            start = max(tx.trade_date, timezone.localdate(change.occurred_at))
    if start is not None and tx.status != Transaction.Status.VOIDED:
        # A failed application has a platform date even when its plan had no numbered slot.
        end = tx.failed_on if tx.status == Transaction.Status.FAILED else None
        yield start, max(start, end) if end is not None else None, current_slot


@dataclass
class PlanHistory:
    """按原币统计实际扣款，并保留所有状态的实扣日期用于判重。"""

    dates: list[date]
    paid_dates: set[date]
    confirmed_count: int
    pending_count: int
    total_invested: Decimal
    due_unconfirmed: int
    occupancy: list[tuple[date, int]]

    def occupied_on(self, day: date) -> int:
        """Read the dated ledger balance after the last known change through that day."""
        after = bisect_right(self.occupancy, day, key=itemgetter(0))
        return self.occupancy[after - 1][1] if after else 0

    def full_on(self, day: date, target: int | None) -> bool:
        """已知扣款及其有日期的处置能否证明该历史期次尚有可用名额。"""
        return target is not None and self.occupied_on(day) >= target

    def balances_between(self, start: date, end: date) -> Iterator[tuple[date, int]]:
        """Yield the opening balance and each dated change inside a single version."""
        first = bisect_right(self.occupancy, start, key=itemgetter(0))
        last = bisect_right(self.occupancy, end, key=itemgetter(0))
        yield start, self.occupancy[first - 1][1] if first else 0
        yield from self.occupancy[first:last]

    @classmethod
    def read(cls, plan: SIPPlan, today: date) -> "PlanHistory":
        """列表批量预取已按归属、来源及类型筛过的交易，以及按生效日倒序的公告。"""
        result = cls([], set(), 0, 0, Decimal("0.00"), 0, [])
        changes: Counter[date] = Counter()
        versions = list(plan.asset.rules.all())
        for tx in plan.transactions.all():
            result.dates.append(tx.trade_date)
            if tx.status != Transaction.Status.VOIDED:
                result.paid_dates.add(tx.trade_date)
            for start, end, _ in occupied_periods(tx):
                changes[start] += 1
                if end is not None:
                    changes[end] -= 1
            if tx.status == Transaction.Status.CONFIRMED:
                result.confirmed_count += 1
                assert tx.confirmed_amount is not None
                result.total_invested += tx.confirmed_amount
            elif tx.status == Transaction.Status.PENDING:
                result.pending_count += 1
                expected = expected_confirm_date(
                    plan.asset, tx.effective_application_date, versions
                )
                if expected is not None and expected < today:
                    result.due_unconfirmed += 1
        occupied = 0
        for day, delta in sorted(changes.items()):
            occupied += delta
            result.occupancy.append((day, occupied))
        result.dates.sort()
        return result
