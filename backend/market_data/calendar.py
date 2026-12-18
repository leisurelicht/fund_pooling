"""交易日历和欧洲央行参考汇率的公布日历。

CN 结合 chinesecalendar 和沪深交易所公告，US 按 NYSE 交易日历计算。
严格查询保留 CalendarExpiredError 契约。状态查询同时返回是否开市和是否按工作日降级。
"""

from __future__ import annotations

import datetime as dt
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from functools import lru_cache
from typing import Literal, NamedTuple, overload
from zoneinfo import ZoneInfo

from chinese_calendar import is_holiday  # type: ignore[import-untyped]

from market_data.models import AssetRule

SHANGHAI = ZoneInfo("Asia/Shanghai")
NEW_YORK = ZoneInfo("America/New_York")
NAV_DEADLINE = time(23, 50)
ONE_DAY = timedelta(days=1)
SATURDAY = 5
SUNDAY = 6
DECEMBER = 12


class TradingDay(NamedTuple):
    """当日是否开市，以及中国日历是否已退回工作日规则。"""

    is_open: bool
    expired: bool = False


@overload
def is_trading_day(market: str, date: dt.date, *, with_status: Literal[True]) -> TradingDay: ...


@overload
def is_trading_day(market: str, date: dt.date, *, with_status: Literal[False] = False) -> bool: ...


def is_trading_day(market: str, date: dt.date, *, with_status: bool = False) -> bool | TradingDay:
    """严格模式返回布尔值；状态模式在数据包越界时返回工作日判断和降级标记。"""
    weekday = date.weekday() < SATURDAY
    if market == "US":
        result = TradingDay(
            weekday and date not in NYSE_SPECIAL_CLOSURES and _is_us_trading_day(date)
        )
    else:
        result = _cn_trading_day(date)
    if with_status:
        return result
    if result.expired and weekday:
        raise CalendarExpiredError(f"chinesecalendar 不覆盖 {date.year} 年，请升级依赖")
    return result.is_open


# ---------------------------------------------------------------------------
# CN
# ---------------------------------------------------------------------------


# 沪深交易所春节休市安排中属于行政工作日的日期。
CN_EXCHANGE_CLOSURES = frozenset(
    {
        dt.date(2004, 1, 19),
        dt.date(2004, 1, 20),
        dt.date(2004, 1, 21),
        dt.date(2005, 2, 7),
        dt.date(2005, 2, 8),
        dt.date(2006, 1, 26),
        dt.date(2006, 1, 27),
        dt.date(2024, 2, 9),
    }
)


class CalendarExpiredError(RuntimeError):
    """chinesecalendar 超出覆盖年份时抛出。"""


@lru_cache(maxsize=366)
def _cn_trading_day(date: dt.date) -> TradingDay:
    """即使是周末也向数据包查询年份，以便在越界首日正确报告覆盖状态。"""
    weekday = date.weekday() < SATURDAY
    try:
        holiday = is_holiday(date)
    except NotImplementedError:
        return TradingDay(weekday, expired=True)
    return TradingDay(weekday and not holiday and date not in CN_EXCHANGE_CLOSURES)


# ---------------------------------------------------------------------------
# US (NYSE)
# ---------------------------------------------------------------------------


NYSE_EARLY_CLOSE_HISTORY_START = 2004
NYSE_JUNETEENTH_FIRST_YEAR = 2022
NYSE_SPECIAL_CLOSURES = frozenset(
    {
        dt.date(2004, 6, 11),  # Reagan national day of mourning
        dt.date(2007, 1, 2),  # Ford national day of mourning
        dt.date(2012, 10, 29),  # Hurricane Sandy
        dt.date(2012, 10, 30),
        dt.date(2018, 12, 5),  # Bush national day of mourning
        dt.date(2025, 1, 9),  # Carter national day of mourning
    }
)


def nyse_core_close(day: dt.date) -> dt.time | None:
    """Scheduled equities core close in New York local time, for an open NYSE session."""
    if not is_trading_day("US", day):
        return None
    if day.year >= NYSE_EARLY_CLOSE_HISTORY_START:
        after_thanksgiving = _nth_weekday(day.year, 11, 3, 4) + dt.timedelta(days=1)
        if day in (after_thanksgiving, dt.date(day.year, 7, 3), dt.date(day.year, 12, 24)):
            return dt.time(13)
    return dt.time(16)


def _is_us_trading_day(date: dt.date) -> bool:  # noqa: PLR0911
    """NYSE 休市日：含固定日期 + 第 N 个周一的节假日 + 观测日规则。"""
    y = date.year

    # 元旦遇周日推到周一，遇周六时前一年的最后一个周五照常开市。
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
    if y >= NYSE_JUNETEENTH_FIRST_YEAR and _match_observed(date, 6, 19):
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


def easter_sunday(year: int) -> dt.date:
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
    return easter_sunday(year) - dt.timedelta(days=2)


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


@lru_cache(maxsize=366)
def ecb_reference_day(day: date) -> date:
    """按 TARGET 日历取截至该日最近的参考汇率公布日，供同步和估值共用。"""
    while True:
        easter = easter_sunday(day.year)
        if (
            day.weekday() < SATURDAY
            and (day.month, day.day) not in {(1, 1), (5, 1), (12, 25), (12, 26)}
            and day not in {easter - 2 * ONE_DAY, easter + ONE_DAY}
        ):
            return day
        day -= ONE_DAY


@dataclass
class Calendar:
    """Apply weekday fallback only for a market whose calendar has expired."""

    expired: bool = False
    closed_through: dict[str, date] = field(default_factory=dict)

    @classmethod
    def at(cls, as_of: datetime | None, *, nav_deadline: bool = False) -> Calendar:
        """Count only completed sessions, and wait until Shanghai 23:50 for a missing NAV."""
        if as_of is None:
            return cls()
        closed = {}
        shanghai = as_of.astimezone(SHANGHAI)
        new_york = as_of.astimezone(NEW_YORK)
        for market, local, end in (
            ("CN", shanghai, time(15)),
            ("US", new_york, nyse_core_close(new_york.date())),
        ):
            closed[market] = (
                local.date() if end is not None and local.time() >= end else local.date() - ONE_DAY
            )
        if nav_deadline:
            settled = (
                shanghai.date() if shanghai.time() >= NAV_DEADLINE else shanghai.date() - ONE_DAY
            )
            closed = {market: min(day, settled) for market, day in closed.items()}
        closed[AssetRule.Calendar.CN_US] = min(closed["CN"], closed["US"])
        return cls(closed_through=closed)

    def is_open(self, market: str, day: date) -> bool:
        """Resolve an individual market or a joint opening date."""
        if market == AssetRule.Calendar.CN_US:
            return self.is_open("CN", day) and self.is_open("US", day)
        status = is_trading_day(market, day, with_status=True)
        self.expired |= status.expired
        return status.is_open
