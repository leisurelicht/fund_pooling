"""Find missing settlements without replaying complete books or reading their valuations."""

from datetime import date

from django.contrib.auth.models import User
from django.db.models import Count, Max, Min, Q

from accounts.locks import locked_book
from market_data.calendar import ONE_DAY
from snapshots import ranges
from snapshots.models import DailySnapshot
from snapshots.rebuilds import queue_rebuild
from transactions.queries import first_posting_dates


def _opening_day(start: date) -> date:
    return start - ONE_DAY if start > date.min else start


def _candidates(through: date) -> set[int]:
    """Rule out complete books in two grouped queries, without taking any owner locks."""
    starts = first_posting_dates(through)
    if not starts:
        return set()
    # With one row per book/day, a full count from the oldest close proves continuity.
    # Earlier unrelated gaps are filtered out by the exact check under the owner lock.
    coverage = (
        DailySnapshot.objects.filter(
            date__range=(_opening_day(min(starts.values())), through), pending_close=False
        )
        .values("user_id")
        .annotate(
            oldest=Min("date"),
            days=Count("date"),
            reference=Max("date", filter=Q(baseline_only=True)),
        )
    )
    for row in coverage.iterator():
        start = starts.get(row["user_id"])
        if (
            start is not None
            and row["oldest"] <= _opening_day(start)
            and row["days"] == (through - row["oldest"]).days + 1
            and (row["reference"] is None or row["reference"] < start)
        ):
            del starts[row["user_id"]]
    return set(starts)


def _first_gap(user_id: int, through: date) -> date | None:
    """Recheck both sides after concurrent settlement, transaction edits or a book clear."""
    start = first_posting_dates(through, user_id=user_id).get(user_id)
    if start is None:
        return None
    expected = _opening_day(start)
    closes = (
        DailySnapshot.objects.filter(
            user_id=user_id, date__range=(expected, through), pending_close=False
        )
        .filter(Q(baseline_only=False) | Q(date__lt=start))
        .order_by("date")
        .values_list("date", flat=True)
    )
    for day in closes.iterator():
        if day != expected:
            break
        if day == through:
            return None
        expected += ONE_DAY
    # The worker builds a missing opening reference as part of the first real day.
    return max(start, expected)


def detect_snapshot_gaps() -> int:
    """Queue the earliest uncovered day per book for the existing background worker."""
    through = ranges.rebuild_through()
    queued = 0
    for user_id in sorted(_candidates(through)):
        try:
            with locked_book(user_id):
                gap = _first_gap(user_id, through)
                if gap and queue_rebuild(user_id=user_id, since=gap, detected_gap=True):
                    queued += 1
        except User.DoesNotExist:
            # The account disappeared between the aggregate scan and the owner lock.
            continue
    return queued
