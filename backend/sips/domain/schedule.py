"""列表预测、历史补扣和实际调度共用的排期规则。"""

from bisect import bisect_left
from dataclasses import dataclass, replace
from datetime import date, datetime

from django.utils import timezone

from market_data.calendar import SATURDAY, Calendar
from sips.domain.cycle import Cycle, DueDeduction, Period, Terms, period_for
from sips.domain.history import PlanHistory
from sips.models import SIPPlan, SIPScheduleWindow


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
        if self.plan.frequency == SIPPlan.Frequency.DAILY:
            return period.skip_reason == "fx_unavailable" and period.scheduled == today
        if (
            self.plan.end_type == SIPPlan.EndType.BY_DATE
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

    def next_period(self, today: date, *, through: date | None = None) -> Period | None:
        """从当期开始预告并保留其原定日。已实扣的日期均不会再次扣款。"""
        plan = self.plan
        occupied = self.history.confirmed_count + self.history.pending_count
        if (
            through is None
            and plan.end_type == SIPPlan.EndType.BY_COUNT
            and occupied >= (plan.end_count or 0)
        ):
            return None
        if (
            plan.frequency in (SIPPlan.Frequency.WEEKLY, SIPPlan.Frequency.BIWEEKLY)
            and plan.on_non_trading == SIPPlan.OnNonTrading.SKIP
            and self.cycle.anchor.weekday() >= SATURDAY
        ):
            return None  # 固定周末且遇休市跳过，没有任何可执行的未来期次。
        end = plan.end_date if plan.end_type == SIPPlan.EndType.BY_DATE else None
        if through is not None:
            end = min(end, through) if end else through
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

    def quota_at_execution(self, day: date) -> tuple[Terms, dict[date, int]] | None:
        """Find the original target and check every later version across the pending interval."""
        terms = self.plan
        until = date.max
        execution_terms: Terms | None = None
        remaining: dict[date, int] = {}
        while True:
            since = terms.schedule_known_since
            start = timezone.localdate(since) if since is not None else date.min
            if terms.end_type == SIPPlan.EndType.BY_COUNT:
                for stamp, occupied in self.history.balances_between(max(day, start), until):
                    if stamp >= until:
                        # 该期次落在其后版本的时间窗内，名额由该版本约束；
                        # 否则旧名额会重复计入已归入新版本的存量实扣。
                        continue
                    room = (terms.end_count or 0) - occupied
                    if room <= 0:
                        return None
                    remaining[stamp] = min(room, remaining.get(stamp, room))
            if start <= day:
                execution_terms = execution_terms or terms
                if (
                    terms.end_type == SIPPlan.EndType.BY_DATE
                    and terms.end_date
                    and day > terms.end_date
                ):
                    return None
            if since is None or start < day:
                break
            prior = self.previous_versions.get(since)
            if prior is None or not prior.continues_cycle:
                if start > day:
                    return None  # Today's active version cannot invent an earlier period.
                break
            if prior.schedule_known_since is not None and prior.schedule_known_since >= since:
                return None
            until, terms = start, prior

        assert execution_terms is not None
        return execution_terms, remaining

    def deduction_on(self, day: date) -> DueDeduction | None:
        """Check today's book, the actual execution period and its available places."""
        current = self.plan
        occupied = self.history.confirmed_count + self.history.pending_count
        if current.end_type == SIPPlan.EndType.BY_COUNT and occupied >= (current.end_count or 0):
            return None
        quota = self.quota_at_execution(day)
        if quota is None:
            return None
        execution_terms, remaining = quota
        # Only continuous revisions were traversed, so the calendar and cycle remain valid.
        period = replace(self, plan=execution_terms).next_period(day, through=day)
        if period is None or period.execution != day:
            return None
        return DueDeduction(period, day in remaining, remaining)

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
