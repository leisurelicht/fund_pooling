"""定投列表与调度共用的原周期和实际执行日推导，只读取计划与扣款事实。"""

from bisect import bisect_left, bisect_right
from collections import Counter
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from operator import itemgetter

from django.utils import timezone

from portfolio.domain import DECEMBER, SATURDAY
from portfolio.domain.applications import expected_confirm_date
from portfolio.domain.valuation import ONE_DAY, Calendar
from portfolio.models import Asset, SIPPlan, SIPScheduleWindow, Transaction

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
        """旧计划若缺少有效的周期配置，保留计划及其真实交易，排期留空。"""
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


def record_quota_changes(tx: Transaction, changes: Counter[date]) -> None:
    """实扣起占一期，已知失败、作废与恢复日才改变历史名额。"""
    changes[tx.trade_date] += 1
    occupied = True
    for event in sorted(tx.status_changes.all(), key=lambda e: (e.occurred_at, e.pk)):
        if event.new_status == Transaction.Status.FAILED:
            continue  # 整笔失败按平台失败日结算。
        now_occupied = event.new_status in (
            Transaction.Status.PENDING,
            Transaction.Status.CONFIRMED,
        )
        if occupied != now_occupied:
            changes[max(tx.trade_date, timezone.localdate(event.occurred_at))] += (
                1 if now_occupied else -1
            )
            occupied = now_occupied
    if occupied and tx.status == Transaction.Status.FAILED and tx.failed_on:
        changes[tx.failed_on] -= 1
    # 缺少作废日期的旧笔无法证实历史哪天腾出了名额，跳过标注从严；
    # 当前进度及未来名额仍严格按流水的实际状态计算。


@dataclass
class PlanHistory:
    """按原币统计实际扣款，并保留所有状态的实扣日期用于判重。"""

    dates: list[date]
    paid_dates: set[date]
    confirmed_count: int
    pending_count: int
    total_invested: Decimal
    due_unconfirmed: int
    occupancy: list[tuple[date, int]]

    def full_on(self, day: date, target: int | None) -> bool:
        """已知扣款及其有日期的处置能否证明该历史期次尚有可用名额。"""
        if target is None:
            return False
        index = bisect_right(self.occupancy, day, key=itemgetter(0))
        return index > 0 and self.occupancy[index - 1][1] >= target

    @classmethod
    def read(cls, plan: SIPPlan, today: date) -> "PlanHistory":
        """列表批量预取已按归属、来源及类型筛过的交易，以及按生效日倒序的公告。"""
        result = cls([], set(), 0, 0, Decimal("0.00"), 0, [])
        changes: Counter[date] = Counter()
        versions = list(plan.asset.rules.all())
        for tx in plan.transactions.all():
            result.dates.append(tx.trade_date)
            if tx.status != Transaction.Status.VOIDED:
                result.paid_dates.add(tx.trade_date)
            record_quota_changes(tx, changes)
            if tx.status == Transaction.Status.CONFIRMED:
                result.confirmed_count += 1
                invested = tx.confirmed_amount if tx.confirmed_amount is not None else tx.amount
                assert invested is not None
                result.total_invested += invested
            elif tx.status == Transaction.Status.PENDING:
                result.pending_count += 1
                expected = expected_confirm_date(
                    plan.asset, tx.effective_application_date, versions
                )
                if expected is not None and expected < today:
                    result.due_unconfirmed += 1
        occupied = 0
        for day, delta in sorted(changes.items()):
            occupied += delta
            result.occupancy.append((day, occupied))
        result.dates.sort()
        return result


@dataclass
class Schedule:
    """可查询的原始期次窗口，排除建计划前和上次恢复日及以前的期次。"""

    plan: Terms
    market: str
    cycle: Cycle
    first_index: int
    history: PlanHistory
    calendar: Calendar
    previous_versions: dict[datetime, SIPScheduleWindow]

    @classmethod
    def for_plan(
        cls,
        plan: Terms,
        market: str,
        history: PlanHistory,
        previous_versions: dict[datetime, SIPScheduleWindow],
    ) -> "Schedule | None":
        """以起始日和最近恢复日计算首个允许扣款的原始期次。"""
        cycle = Cycle.for_plan(plan)
        if cycle is None:
            return None
        first = cycle.index(plan.start_date)
        if cycle.scheduled(first) != plan.start_date:
            first += 1
        if plan.last_resumed_on:
            first = max(first, cycle.index(plan.last_resumed_on) + 1)
        return cls(plan, market, cycle, first, history, Calendar(), previous_versions)

    def last_skip(self, today: date) -> Period | None:
        """倒推最近一次因休市未执行的期次，有实际扣款的周期不标为漏扣。"""
        if self.plan.frequency == SIPPlan.Frequency.DAILY:
            return None
        through = (
            min(today, self.plan.end_date or today) if self.plan.end_type == "by_date" else today
        )
        first = self.first_index
        if self.plan.schedule_known_since is not None:
            version_day = timezone.localdate(self.plan.schedule_known_since)
            index = self.cycle.index(version_day)
            first = max(first, index + int(self.cycle.scheduled(index) != version_day))
        for index in range(self.cycle.index(through), first - 1, -1):
            scheduled = self.cycle.scheduled(index)
            assert scheduled is not None
            following = self.cycle.scheduled(index + 1)
            period = period_for(self.plan, self.market, scheduled, following, self.calendar)
            if period.skip_reason and self.eligible_original(scheduled, today):
                booked = bisect_left(self.history.dates, scheduled)
                if booked == len(self.history.dates) or (
                    following and self.history.dates[booked] >= following
                ):
                    return period
        return None

    def eligible_original(self, scheduled: date, today: date) -> bool:
        """仅跨连续的原周期。变更当天必须能证明各版均有资格执行该期。"""
        terms = self.plan
        while (since := terms.schedule_known_since) is not None:
            boundary = timezone.localdate(since)
            if not scheduled <= boundary <= today:
                break
            if scheduled == boundary and not self.eligible_under(terms, scheduled):
                return False
            prior = self.previous_versions.get(since)
            if prior is None or not prior.continues_cycle:
                return False
            if prior.schedule_known_since is not None and prior.schedule_known_since >= since:
                return False
            if prior.end_type == SIPPlan.EndType.BY_DATE and prior.end_date is not None:
                # 到期后才延长期限，已过期的原期不会重新进入顺延。
                if prior.end_date < boundary:
                    return False
            terms = prior
        return self.eligible_under(terms, scheduled)

    def eligible_under(self, terms: Terms, day: date) -> bool:
        """按该版目标和原定日名额判断，按日期的截止日含当天。"""
        if terms.end_type == SIPPlan.EndType.BY_COUNT:
            return not self.history.full_on(day, terms.end_count)
        return (
            terms.end_type != SIPPlan.EndType.BY_DATE
            or terms.end_date is None
            or day <= terms.end_date
        )

    def shows_skip(self, period: Period, today: date) -> bool:
        """跳过仅标记原期，整期休市另保留到紧接的一期，供核对重合扣款。"""
        if (
            self.plan.frequency == SIPPlan.Frequency.DAILY
            or self.plan.end_type == SIPPlan.EndType.BY_DATE
            and self.plan.end_date is not None
            and today > self.plan.end_date
        ):
            return False
        index = self.cycle.index(today)
        original = self.cycle.index(period.scheduled)
        prior_collision = period.skip_reason == "postpone_exceeded" and original + 1 == index
        return (
            original >= self.first_index
            and self.cycle.scheduled(original) == period.scheduled
            and (original == index or prior_collision)
            and self.eligible_original(period.scheduled, today)
        )

    def next_period(self, today: date) -> Period | None:
        """从当期开始预告并保留其原定日。已实扣的日期均不会再次扣款。"""
        plan = self.plan
        occupied = self.history.confirmed_count + self.history.pending_count
        if plan.end_type == SIPPlan.EndType.BY_COUNT and occupied >= (plan.end_count or 0):
            return None
        if (
            plan.frequency in (SIPPlan.Frequency.WEEKLY, SIPPlan.Frequency.BIWEEKLY)
            and plan.on_non_trading == SIPPlan.OnNonTrading.SKIP
            and self.cycle.anchor.weekday() >= SATURDAY
        ):
            return None  # 固定周末且遇休市跳过，没有任何可执行的未来期次。
        end = plan.end_date if plan.end_type == SIPPlan.EndType.BY_DATE else None
        index = max(self.first_index, self.cycle.index(today))
        while (scheduled := self.cycle.scheduled(index)) is not None and (
            not end or scheduled <= end
        ):
            index += 1
            period = period_for(
                plan, self.market, scheduled, self.cycle.scheduled(index), self.calendar
            )
            day = period.execution
            if day is not None and day >= today:
                # 从原定日起到执行日，顺延的是同一期，查询日变化不应改变其资格。
                if (
                    scheduled <= today
                    and scheduled < day
                    and not self.eligible_original(scheduled, today)
                ):
                    continue
                if end and day > end:
                    return None
                booked = bisect_left(self.history.dates, day)
                if booked == len(self.history.dates) or self.history.dates[booked] != day:
                    return period
        return None

    def current_postponement(self, today: date, upcoming: Period | None) -> Period | None:
        """顺延说明跟随原期。实扣后保留到下一原定日，无实扣则仅预告可执行的本期。"""
        if (
            self.plan.frequency == SIPPlan.Frequency.DAILY
            or self.plan.on_non_trading != SIPPlan.OnNonTrading.POSTPONE
        ):
            return None
        index = self.cycle.index(today)
        scheduled = self.cycle.scheduled(index)
        if index < self.first_index or scheduled is None:
            return None
        if upcoming and upcoming.scheduled == scheduled:
            return upcoming if upcoming.execution != scheduled else None
        if not self.history.paid_dates:
            return None
        period = period_for(
            self.plan, self.market, scheduled, self.cycle.scheduled(index + 1), self.calendar
        )
        day = period.execution
        end = self.plan.end_date if self.plan.end_type == SIPPlan.EndType.BY_DATE else None
        if (
            day is not None
            and scheduled < day <= today
            and day in self.history.paid_dates
            and (end is None or day <= end)
            and self.eligible_original(scheduled, today)
        ):
            return period
        return None


@dataclass
class PlanRow:
    """计划本身及同一次查询生成的列表字段。"""

    plan: SIPPlan
    history: PlanHistory
    next_period: Period | None
    current_postponement: Period | None
    last_skip: Period | None
    show_last_skip: bool

    @property
    def next_deduction_date(self) -> date | None:
        """按同一期次的实际执行日排序并展示。"""
        return self.next_period.execution if self.next_period else None

    @classmethod
    def from_plan(cls, plan: SIPPlan, today: date) -> "PlanRow":
        """计算一个计划的字段，空排期仍展示历史实扣和确认情况。"""
        history = PlanHistory.read(plan, today)
        prior_versions = list(plan.past_schedules.all())
        previous_by_end = {prior.ended_at: prior for prior in prior_versions}
        current = None
        if plan.status == SIPPlan.Status.ACTIVE and plan.asset.status == Asset.Status.NORMAL:
            current = Schedule.for_plan(plan, plan.asset.market, history, previous_by_end)
        last_skip = current.last_skip(today) if current else None
        for prior in prior_versions:
            if last_skip is not None:
                break
            previous = Schedule.for_plan(prior, prior.market, history, previous_by_end)
            if previous is not None:
                # 变更日内无法证明原期次是在变更前还是变更后执行的。
                through = min(today, timezone.localdate(prior.ended_at) - ONE_DAY)
                last_skip = previous.last_skip(through)
        upcoming = current.next_period(today) if current else None
        return cls(
            plan,
            history,
            upcoming,
            current.current_postponement(today, upcoming) if current else None,
            last_skip,
            bool(current and last_skip and current.shows_skip(last_skip, today)),
        )
