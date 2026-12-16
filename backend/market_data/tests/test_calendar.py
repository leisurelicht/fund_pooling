"""国内外交易日、交易所特殊休市及收盘时间。"""

from datetime import date, datetime, time, timedelta

from django.test import SimpleTestCase

from market_data.calendar import Calendar, CalendarExpiredError, is_trading_day, nyse_core_close
from market_data.providers import sources


class TradingDayTests(SimpleTestCase):
    """交易日历：CN 走数据包，US 按 NYSE 规则。"""

    def test_weekend_is_not_trading_day(self) -> None:
        """周六 / 周日两个市场都休市。"""
        for day in (date(2026, 4, 4), date(2026, 4, 5)):
            with self.subTest(date=day):
                self.assertFalse(is_trading_day("CN", day))
                self.assertFalse(is_trading_day("US", day))

    def test_cn_holiday_and_workday(self) -> None:
        """元旦休市，节后第一个工作日开市。"""
        self.assertFalse(is_trading_day("CN", date(2026, 1, 1)))
        self.assertTrue(is_trading_day("CN", date(2026, 1, 5)))

    def test_us_holidays(self) -> None:
        """独立日观察日、感恩节、Good Friday 都休市。"""
        cases = {
            date(2026, 7, 3): "独立日观察日",
            date(2026, 11, 26): "感恩节",
            date(2026, 4, 3): "Good Friday",
        }
        for day, label in cases.items():
            with self.subTest(holiday=label):
                self.assertFalse(is_trading_day("US", day))

    def test_us_regular_weekday(self) -> None:
        """普通工作日开市（Good Friday 前一天）。"""
        self.assertTrue(is_trading_day("US", date(2026, 4, 2)))

    def test_unknown_market_falls_back_to_cn(self) -> None:
        """未知市场按 CN 规则处理。"""
        self.assertFalse(is_trading_day("XX", date(2026, 1, 1)))

    def test_expired_calendar_raises(self) -> None:
        """数据包不覆盖的年份必须明确失败，不能当交易日。"""
        with self.assertRaises(CalendarExpiredError):
            is_trading_day("CN", date(2099, 1, 5))

    def test_coverage_and_weekday_fallback(self) -> None:
        """2027 年合法假日与周末补班仍休市；2028 年周末和工作日均报告降级。"""
        for iso, expected in (
            ("2027-02-05", (False, False)),
            ("2027-02-14", (False, False)),
            ("2027-02-15", (True, False)),
            ("2027-12-31", (True, False)),
            ("2028-01-01", (False, True)),
            ("2028-01-02", (False, True)),
            ("2028-01-03", (True, True)),
        ):
            with self.subTest(iso=iso):
                self.assertEqual(
                    is_trading_day("CN", date.fromisoformat(iso), with_status=True), expected
                )
        holiday = date(2028, 1, 17)  # NYSE 的 MLK Day 不受国内日历降级影响。
        self.assertEqual(is_trading_day("CN", holiday, with_status=True), (True, True))
        self.assertEqual(is_trading_day("US", holiday, with_status=True), (False, False))

    def test_mainland_spring_festival_exchange_dates(self) -> None:
        """The exchanges can close on a weekday outside the statutory holiday."""
        calendar = Calendar()
        for before, extra, reopening in [
            (date(2004, 1, 16), [19, 20, 21], date(2004, 1, 29)),
            (date(2005, 2, 4), [7, 8], date(2005, 2, 16)),
            (date(2006, 1, 25), [26, 27], date(2006, 2, 6)),
            (date(2024, 2, 8), [9], date(2024, 2, 19)),
        ]:
            with self.subTest(year=before.year):
                self.assertTrue(calendar.is_open("CN", before))
                self.assertTrue(calendar.is_open("CN", reopening))
                for d in extra:
                    day = before.replace(day=d)
                    self.assertFalse(calendar.is_open("CN", day))
                    self.assertFalse(calendar.is_open("CN_US", day))

    def test_nyse_historical_holidays_and_special_closures(self) -> None:
        """Juneteenth starts in 2022. Full-day closures override normal weekdays."""
        for open_day in [date(2021, 6, 18), date(2021, 12, 31), date(2022, 6, 17)]:
            self.assertEqual(nyse_core_close(open_day), time(16))
        for closed in [
            date(2004, 6, 11),
            date(2007, 1, 2),
            date(2012, 10, 29),
            date(2012, 10, 30),
            date(2018, 12, 5),
            date(2022, 6, 20),  # Sunday holiday observed on Monday
            date(2023, 6, 19),
            date(2025, 1, 9),
            date(2027, 6, 18),  # Saturday holiday observed on Friday
        ]:
            with self.subTest(day=closed):
                self.assertIsNone(nyse_core_close(closed))
                self.assertFalse(Calendar().is_open("CN_US", closed))

    def test_nyse_core_session_uses_local_schedule_and_dst(self) -> None:
        """Check core equity hours against NYSE dates, including observed holidays."""
        for day, end, shanghai_hour in [
            (date(2004, 11, 26), 13, 2),
            (date(2025, 7, 3), 13, 1),
            (date(2026, 7, 2), 16, 4),
            (date(2026, 11, 25), 16, 5),
            (date(2026, 11, 27), 13, 2),
            (date(2026, 12, 24), 13, 2),
            (date(2027, 11, 26), 13, 2),
            (date(2028, 7, 3), 13, 1),
        ]:
            with self.subTest(day=day):
                self.assertEqual(nyse_core_close(day), time(end))
                at = datetime.combine(
                    day + timedelta(days=1), time(shanghai_hour), tzinfo=sources.SHANGHAI
                )
                self.assertLess(Calendar.at(at - timedelta(minutes=1)).closed_through["US"], day)
                self.assertEqual(Calendar.at(at).closed_through["US"], day)
        for holiday in [
            date(2026, 7, 3),
            date(2026, 11, 26),
            date(2026, 12, 25),
            date(2027, 12, 24),
        ]:
            with self.subTest(holiday=holiday):
                self.assertIsNone(nyse_core_close(holiday))
                self.assertFalse(Calendar().is_open("CN_US", holiday))
