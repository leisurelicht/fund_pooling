"""交易日历：按市场判断某一天是否为交易日。

CN 使用 chinesecalendar 数据包，US 按 NYSE 规则自行计算（含 Good Friday）。
数据包未覆盖的年份抛 CalendarExpiredError，由调用方决定提示升级还是降级——
宁可明确失败，也不要把未知的节假日当成交易日静默算错。
"""

from __future__ import annotations

import datetime as dt
from functools import lru_cache

from chinese_calendar import is_holiday  # type: ignore[import-untyped]

SATURDAY = 5
SUNDAY = 6
DECEMBER = 12


def is_trading_day(market: str, date: dt.date) -> bool:
    """返回该市场在该日期是否为交易日。"""
    if date.weekday() >= SATURDAY:
        return False  # 周六/周日全球休市

    if market == "CN":
        return _is_cn_trading_day(date)
    if market == "US":
        return _is_us_trading_day(date)

    # 未知市场退回 CN 规则
    return _is_cn_trading_day(date)


# ---------------------------------------------------------------------------
# CN
# ---------------------------------------------------------------------------


class CalendarExpiredError(RuntimeError):
    """chinesecalendar 超出覆盖年份时抛出。"""


@lru_cache(maxsize=366)
def _is_cn_trading_day(date: dt.date) -> bool:
    """周一至周五且非法定节假日。"""

    try:
        return not is_holiday(date)
    except NotImplementedError:
        raise CalendarExpiredError(f"chinesecalendar 不覆盖 {date.year} 年，请升级依赖") from None


# ---------------------------------------------------------------------------
# US (NYSE)
# ---------------------------------------------------------------------------


def _is_us_trading_day(date: dt.date) -> bool:  # noqa: PLR0911
    """NYSE 休市日：含固定日期 + 第 N 个周一的节假日 + 观测日规则。"""
    y = date.year

    # 新年 (1/1，遇周六提前到周五，遇周日推到周一)
    if _match_observed(date, 1, 1):
        return False

    # Martin Luther King Jr. Day (1 月第三个周一)
    if date == _nth_weekday(y, 1, 0, 3):
        return False

    # Washington's Birthday (2 月第三个周一)
    if date == _nth_weekday(y, 2, 0, 3):
        return False

    # Good Friday（复活节前的周五，NYSE 休市）
    if date == _good_friday(y):
        return False

    # Memorial Day (5 月最后一个周一)
    if date == _last_weekday(y, 5, 0):
        return False

    # Juneteenth (6/19，遇周六提前到周五，遇周日推到周一)
    if _match_observed(date, 6, 19):
        return False

    # Independence Day (7/4，同上)
    if _match_observed(date, 7, 4):
        return False

    # Labor Day (9 月第一个周一)
    if date == _nth_weekday(y, 9, 0, 1):
        return False

    # Thanksgiving (11 月第四个周四)
    if date == _nth_weekday(y, 11, 3, 4):
        return False

    # Christmas (12/25，同上)
    if _match_observed(date, 12, 25):
        return False

    return True


def _easter_sunday(year: int) -> dt.date:
    """按匿名格里高利算法计算复活节（Meeus/Jones/Butcher）。"""
    a = year % 19
    b = year // 100
    c = year % 100
    d = b // 4
    e = b % 4
    f = (b + 8) // 25
    g = (b - f + 1) // 3
    h = (19 * a + b - d - g + 15) % 30
    i = c // 4
    k = c % 4
    offset = (32 + 2 * e + 2 * i - h - k) % 7
    m = (a + 11 * h + 22 * offset) // 451
    month = (h + offset - 7 * m + 114) // 31
    day = ((h + offset - 7 * m + 114) % 31) + 1
    return dt.date(year, month, day)


def _good_friday(year: int) -> dt.date:
    """复活节前的周五。"""
    return _easter_sunday(year) - dt.timedelta(days=2)


def _match_observed(date: dt.date, month: int, day: int) -> bool:
    """「遇周六提前到周五，遇周日推迟到周一」的观测日规则。"""
    if date.month != month:
        return False
    holiday = dt.date(date.year, month, day)
    if date == holiday:
        return True
    if holiday.weekday() == SATURDAY and date == holiday - dt.timedelta(days=1):
        return True  # 周六 → 周五休
    if holiday.weekday() == SUNDAY and date == holiday + dt.timedelta(days=1):
        return True  # 周日 → 周一休
    return False


def _nth_weekday(year: int, month: int, weekday: int, n: int) -> dt.date:
    """返回该月第 n 个指定周几的日期。"""
    first = dt.date(year, month, 1)
    days_ahead = (weekday - first.weekday()) % 7
    return first + dt.timedelta(days=days_ahead + (n - 1) * 7)


def _last_weekday(year: int, month: int, weekday: int) -> dt.date:
    """返回该月最后一个指定周几的日期。"""
    last_day = (
        dt.date(year, month + 1, 1) - dt.timedelta(days=1)
        if month < DECEMBER
        else dt.date(year, DECEMBER, 31)
    )
    days_behind = (last_day.weekday() - weekday) % 7
    return last_day - dt.timedelta(days=days_behind)
