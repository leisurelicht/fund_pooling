"""原定扣款周期和遇休市时单个期次的执行日。"""

from dataclasses import dataclass
from datetime import date

from market_data.calendar import DECEMBER, ONE_DAY, Calendar
from sips.models import SIPPlan, SIPScheduleWindow

type Terms = SIPPlan | SIPScheduleWindow

DAYS_PER_WEEK = 7
LAST_MONTHLY_DAY = 28


@dataclass(frozen=True)
class Cycle:
    """周期零点可早于起始日；双周始终锚定起始日所在的自然周。"""

    anchor: date
    interval_days: int | None

    @classmethod
    def for_plan(cls, plan: Terms) -> "Cycle | None":
        """没有有效的周期锚点时无法计算期次。"""
        start = plan.start_date
        day = plan.deduction_day
        if plan.frequency == SIPPlan.Frequency.DAILY:
            return cls(start, 1)
        if plan.frequency == SIPPlan.Frequency.MONTHLY:
            return cls(start.replace(day=day), None) if day and day <= LAST_MONTHLY_DAY else None
        if not day or day > DAYS_PER_WEEK:
            return None
        if plan.frequency not in (SIPPlan.Frequency.WEEKLY, SIPPlan.Frequency.BIWEEKLY):
            return None
        interval = (
            DAYS_PER_WEEK if plan.frequency == SIPPlan.Frequency.WEEKLY else 2 * DAYS_PER_WEEK
        )
        ordinal = start.toordinal() + day - start.isoweekday()
        return (
            cls(date.fromordinal(ordinal), interval)
            if 1 <= ordinal <= date.max.toordinal()
            else None
        )

    def index(self, day: date) -> int:
        """返回不晚于指定日期的最近原定期次序号。"""
        if self.interval_days is not None:
            return (day - self.anchor).days // self.interval_days
        months = (day.year - self.anchor.year) * DECEMBER + day.month - self.anchor.month
        return months - int(day.day < self.anchor.day)

    def scheduled(self, index: int) -> date | None:
        """按原周期独立取原定扣款日。超出可表示日期时无期次。"""
        if self.interval_days is not None:
            ordinal = self.anchor.toordinal() + index * self.interval_days
            return date.fromordinal(ordinal) if 1 <= ordinal <= date.max.toordinal() else None
        year, month = divmod(self.anchor.year * DECEMBER + self.anchor.month - 1 + index, DECEMBER)
        return date(year, month + 1, self.anchor.day) if 1 <= year <= date.max.year else None


@dataclass(frozen=True)
class Period:
    """单期原定日期、实际可执行日或未执行原因。"""

    scheduled: date
    execution: date | None
    skip_reason: str | None = None


@dataclass(frozen=True)
class DueDeduction:
    """The executable period and the unoccupied places under its actual count target."""

    period: Period
    count_limited: bool
    remaining: dict[date, int]


def period_for(
    plan: Terms, market: str, scheduled: date, following: date | None, calendar: Calendar
) -> Period:
    """两市共同开市才可扣款，顺延始终止于下期原定日之前。"""
    day = scheduled
    while True:
        domestic_open = calendar.is_open("CN", day)
        if domestic_open and (market == "CN" or calendar.is_open(market, day)):
            return Period(scheduled, day)
        if plan.frequency == SIPPlan.Frequency.DAILY:
            return Period(scheduled, None)
        if plan.on_non_trading == SIPPlan.OnNonTrading.SKIP:
            return Period(
                scheduled, None, "overseas_holiday" if domestic_open else "domestic_holiday"
            )
        if day == date.max or day + ONE_DAY == following:
            return Period(scheduled, None, "postpone_exceeded")
        day += ONE_DAY
