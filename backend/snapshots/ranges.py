"""交易回执、后台补算和手动恢复共用的自然日区间。"""

from datetime import date, timedelta

from django.utils import timezone

from market_data.calendar import ONE_DAY, SHANGHAI
from portfolio.domain.valuation import settlement_cutoff
from snapshots.models import DailySnapshot, SnapshotRebuild

MAX_RECALCULATION_DAYS = 365


def rebuild_through(user_id: int | None = None) -> date:
    """Detect only due closes. A book replay also refreshes its existing intraday preview."""
    now = timezone.now()
    today = now.astimezone(SHANGHAI).date()
    if now >= settlement_cutoff(today) or (
        user_id is not None and DailySnapshot.objects.filter(user_id=user_id, date=today).exists()
    ):
        return today
    return today - ONE_DAY


def _split(since: date, last: date) -> list[dict[str, date]]:
    length = (last - since).days + 1
    return [
        {
            "from_date": since + timedelta(days=offset),
            "to_date": since + timedelta(days=min(offset + MAX_RECALCULATION_DAYS, length) - 1),
        }
        for offset in range(0, length, MAX_RECALCULATION_DAYS)
    ]


def recalculate_ranges(user_id: int, since: date | None) -> list[dict[str, date]]:
    """Split the affected calendar interval into consecutive manual recovery ranges."""
    return _split(since, rebuild_through(user_id)) if since else []


def pending_ranges(job: SnapshotRebuild) -> list[dict[str, date]]:
    """Report disjoint corrections without counting unaffected days or duplicating a replay."""
    intervals = [(day, day) for day in job.reprice_dates]
    if job.from_date:
        through = rebuild_through(job.user_id)
        if job.from_date <= through:
            intervals.append((job.from_date, through))
    merged: list[tuple[date, date]] = []
    for start, end in sorted(intervals):
        if merged and start - merged[-1][1] <= ONE_DAY:
            merged[-1] = (merged[-1][0], max(end, merged[-1][1]))
        else:
            merged.append((start, end))
    return [part for start, end in merged for part in _split(start, end)]
