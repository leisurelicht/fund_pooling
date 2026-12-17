"""从已日结快照读取收益走势，保留缺口，不在读取时重算历史。"""

from calendar import monthrange
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal
from itertools import groupby

from django.contrib.auth.models import User

from snapshots.history import SettledDay, settled_days

RANGES: dict[str, int | None] = {"month": 30, "quarter": 90, "year": 365, "all": None}
ONE_DAY = timedelta(days=1)


@dataclass(frozen=True)
class GainPoint:
    """同总览的累计收益口径，缺少估值时不展示部分合计。"""

    date: date
    total_gain: Decimal | None
    holding_gain: Decimal | None
    realized_gain: Decimal
    missing_price: int
    missing_fx: int
    estimated: bool


@dataclass(frozen=True)
class MonthGain:
    """所选区间与该月交集内的日收益之和，缺日或缺基准时留空。"""

    start: date
    end: date
    gain: Decimal | None
    unavailable_days: int
    estimated: bool


@dataclass(frozen=True)
class Performance:
    """按时间正序查看累计收益，按月倒序查看区间收益。"""

    points: list[GainPoint]
    months: list[MonthGain]


def _point(snap: SettledDay) -> GainPoint:
    complete = not (snap.missing_price or snap.missing_fx)
    return GainPoint(
        date=snap.date,
        total_gain=snap.holding_gain + snap.realized_gain if complete else None,
        holding_gain=snap.holding_gain if complete else None,
        realized_gain=snap.realized_gain,
        missing_price=snap.missing_price,
        missing_fx=snap.missing_fx,
        estimated=complete and snap.revisable,
    )


def performance(user: User, period: str, *, today: date) -> Performance:
    """只取指定用户定稿的每日记录，向前多读一天以校验区间首日的基准。"""
    days = RANGES[period]
    start = today - timedelta(days=days - 1) if days is not None else None
    history = settled_days(user, start - ONE_DAY if start else None, today)
    points: list[GainPoint] = []
    daily: dict[date, Decimal] = {}
    estimated: set[date] = set()
    previous = None
    for snap in history:
        point = _point(snap)
        if not snap.baseline_only and (start is None or snap.date >= start):
            points.append(point)
            # 快照的涨跌可能跨越多日甚至跨月，不能归到最后一天。
            if (
                previous is not None
                and snap.date - previous.date == ONE_DAY
                and previous.total_gain is not None
                and point.total_gain is not None
                and snap.daily_gain is not None
            ):
                daily[snap.date] = snap.daily_gain
                if previous.estimated or point.estimated:
                    estimated.add(snap.date)
        previous = point
    return Performance(points, _months(points, daily, estimated))


def _months(
    points: list[GainPoint], daily: dict[date, Decimal], estimated: set[date]
) -> list[MonthGain]:
    months = []
    for first, rows in groupby(points, key=lambda p: p.date.replace(day=1)):
        start = max(first, points[0].date)
        last = first.replace(day=monthrange(first.year, first.month)[1])
        end = min(last, points[-1].date)
        dates = [p.date for p in rows if p.date in daily]
        amounts = [daily[day] for day in dates]
        unavailable = (end - start).days + 1 - len(amounts)
        gain = None if unavailable else sum(amounts, Decimal(0))
        provisional = gain is not None and not estimated.isdisjoint(dates)
        months.append(MonthGain(start, end, gain, unavailable, provisional))
    return months[::-1]
