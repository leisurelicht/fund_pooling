"""从已结算的交易还原当前持有资产的历次持有区间。"""

from collections import defaultdict
from datetime import date
from decimal import Decimal

from django.contrib.auth.models import User

from market_data.calendar import ONE_DAY
from transactions.domain.ledger import ZERO, load_ledger

type HoldingIntervals = dict[int, list[tuple[date, date]]]


def holding_intervals(user: User, day: date) -> HoldingIntervals:
    """按资产汇总同日份额变动，让跨渠道转移不打断持有区间。"""
    changes: dict[int, dict[date, Decimal]] = defaultdict(lambda: defaultdict(Decimal))
    for event in load_ledger(user, day).settlements:
        changes[event.order.asset_id][event.day] += event.share_change
    result = {}
    for key, daily in changes.items():
        units = ZERO
        start = None
        periods = []
        for effective, change in daily.items():  # load_ledger orders settlements by effective day
            units += change
            if units > 0 and start is None:
                start = effective
            elif units <= 0 and start is not None:
                periods.append((start, effective - ONE_DAY))
                start = None
        if start is not None:
            result[key] = [*periods, (start, day)]
    return result
