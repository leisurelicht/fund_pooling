"""只读的日结收益序列，不带完整交易和冻结的行情明细。"""

from collections.abc import Iterator
from datetime import date
from decimal import Decimal
from typing import NamedTuple

from django.contrib.auth.models import User
from django.db.models import Q

from snapshots.models import DailySnapshot


class SettledDay(NamedTuple):
    """一次已定稿日结。仍依赖旧报价的估值会在行情到达后更新。"""

    date: date
    holding_gain: Decimal
    realized_gain: Decimal
    daily_gain: Decimal | None
    missing_price: int
    missing_fx: int
    revisable: bool
    baseline_only: bool


def settled_days(user: User, start: date | None, end: date) -> Iterator[SettledDay]:
    """只读本人的已结算数据，按日顺序返回，排除未定稿的试算。"""
    history = DailySnapshot.objects.filter(user=user, date__lte=end, pending_close=False)
    if start is not None:
        history = history.filter(date__gte=start)
    rows = (
        history.order_by("date")
        .annotate(revisable=~Q(valuation_inputs=[]))
        .values_list(
            "date",
            "holding_gain",
            "realized_gain",
            "daily_gain",
            "missing_price",
            "missing_fx",
            "revisable",
            "baseline_only",
        )
    )
    for row in rows.iterator():
        yield SettledDay(*row)
