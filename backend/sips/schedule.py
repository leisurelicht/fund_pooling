"""定投列表与调度共用的原周期和实际执行日推导，只读取计划与扣款事实。"""

from bisect import bisect_left, bisect_right
from collections import Counter
from collections.abc import Iterator
from dataclasses import dataclass, replace
from datetime import date, datetime
from decimal import Decimal
from operator import itemgetter
from uuid import UUID

from django.contrib.auth.models import User
from django.db import models
from django.utils import timezone

from market_data.calendar import DECEMBER, ONE_DAY, SATURDAY, Calendar
from market_data.models import Asset
from sips.models import SIPPlan, SIPScheduleWindow
from transactions.domain.applications import expected_confirm_date
from transactions.models import Transaction

type Terms = SIPPlan | SIPScheduleWindow

DAYS_PER_WEEK = 7
LAST_MONTHLY_DAY = 28


def sip_plan_rows(user: User) -> models.QuerySet[SIPPlan]:
    """Load only this book's plans, with the same facts for list and write responses."""
    plans = SIPPlan.objects.filter(user=user, channel__user=user)
    deductions = Transaction.objects.filter(
        user=user,
        type=Transaction.Type.BUY,
        venue=Transaction.Venue.OTC,
        source=Transaction.Source.SIP,
    ).only(
        "sip_plan_id",
        "status",
        "trade_date",
        "failed_on",
        "effective_application_date",
        "confirmed_amount",
        "amount",
    )
    return plans.select_related("asset", "channel__preset").prefetch_related(
        "asset__rules",
        "past_schedules",
        "fx_skips",
        models.Prefetch(
            "transactions", queryset=deductions.order_by().prefetch_related("status_changes")
        ),
    )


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


def occupied_periods(
    tx: Transaction, current_slot: UUID | None = None
) -> Iterator[tuple[date, date | None, UUID | None]]:
    """Actual occupancy intervals [debit/restore, release), optionally with their slot identity."""
    start: date | None = tx.trade_date
    for change in sorted(tx.status_changes.all(), key=lambda event: (event.occurred_at, event.pk)):
        if change.new_status in (Transaction.Status.FAILED, Transaction.Status.VOIDED):
            if start is not None:
                end = (
                    tx.failed_on
                    if change.new_status == Transaction.Status.FAILED
                    else max(tx.trade_date, timezone.localdate(change.occurred_at))
                )
                # A platform outcome can be dated before a later bookkeeping restore.
                yield start, max(start, end) if end is not None else None, change.quota_slot
                start = None
        elif start is None:
            start = max(tx.trade_date, timezone.localdate(change.occurred_at))
    if start is not None:
        end = None
        if tx.status == Transaction.Status.FAILED:
            end = tx.failed_on
        elif tx.status == Transaction.Status.VOIDED:
            # Without a dated release, the current observation only proves it is free now.
            end = max(tx.trade_date, timezone.localdate())
        yield start, max(start, end) if end is not None else None, current_slot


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

    def occupied_on(self, day: date) -> int:
        """Read the dated ledger balance after the last known change through that day."""
        after = bisect_right(self.occupancy, day, key=itemgetter(0))
        return self.occupancy[after - 1][1] if after else 0

    def full_on(self, day: date, target: int | None) -> bool:
        """已知扣款及其有日期的处置能否证明该历史期次尚有可用名额。"""
        return target is not None and self.occupied_on(day) >= target

    def balances_between(self, start: date, end: date) -> Iterator[tuple[date, int]]:
        """Yield the opening balance and each dated change inside a single version."""
        first = bisect_right(self.occupancy, start, key=itemgetter(0))
        last = bisect_right(self.occupancy, end, key=itemgetter(0))
        yield start, self.occupancy[first - 1][1] if first else 0
        yield from self.occupancy[first:last]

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
            for start, end, _ in occupied_periods(tx):
                changes[start] += 1
                if end is not None:
                    changes[end] -= 1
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
        forecast_from = today
        for missed in plan.fx_skips.all():
            if last_skip and missed.scheduled <= last_skip.scheduled:
                break
            if missed.execution <= today and missed.execution not in history.dates:
                last_skip = Period(missed.scheduled, None, "fx_unavailable")
                # An attempted debit is no longer upcoming. Keep the actual
                # execution day eligible for a separate historical retry.
                if missed.execution == today and today < date.max:
                    forecast_from += ONE_DAY
                break
        upcoming = current.next_period(forecast_from) if current else None
        return cls(
            plan,
            history,
            upcoming,
            current.current_postponement(today, upcoming) if current else None,
            last_skip,
            bool(current and last_skip and current.shows_skip(last_skip, today)),
        )
