"""交易写入后向用户建议重算的快照区间。"""

from datetime import date

from snapshots.models import DailySnapshot

MAX_RECALCULATION_DAYS = 365


def recalculate_ranges(user_id: int, since: date) -> list[dict[str, date]]:
    """Batch the existing snapshots affected by this dated ledger event."""
    days = (
        DailySnapshot.objects.filter(user_id=user_id, date__gte=since)
        .order_by("date")
        .values_list("date", flat=True)
    )
    ranges: list[dict[str, date]] = []
    for day in days.iterator():
        if ranges and (day - ranges[-1]["from_date"]).days < MAX_RECALCULATION_DAYS:
            ranges[-1]["to_date"] = day
        else:
            ranges.append({"from_date": day, "to_date": day})
    return ranges
