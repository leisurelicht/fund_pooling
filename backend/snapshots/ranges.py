"""交易回执、后台补算和手动恢复共用的自然日区间。"""

from datetime import date, timedelta

from django.utils import timezone

from market_data.calendar import ONE_DAY, SHANGHAI
from portfolio.domain.valuation import settlement_cutoff
from snapshots.models import DailySnapshot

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


def recalculate_ranges(user_id: int, since: date | None) -> list[dict[str, date]]:
    """Split the affected calendar interval into consecutive manual recovery ranges."""
    if since is None:
        return []
    last = rebuild_through(user_id)
    return [
        {
            "from_date": since + timedelta(days=offset),
            "to_date": min(since + timedelta(days=offset + MAX_RECALCULATION_DAYS - 1), last),
        }
        for offset in range(0, (last - since).days + 1, MAX_RECALCULATION_DAYS)
    ]
