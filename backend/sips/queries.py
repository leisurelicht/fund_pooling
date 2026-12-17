"""在同一用户范围内读取计划、扣款和版本，供列表、调度与行情同步使用。"""

from dataclasses import dataclass
from datetime import date
from uuid import UUID

from django.contrib.auth.models import User
from django.db import models
from django.db.models import Exists, OuterRef, Q
from django.utils import timezone

from market_data.calendar import ONE_DAY
from market_data.models import Asset
from sips.domain.cycle import Period
from sips.domain.history import PlanHistory
from sips.domain.schedule import Schedule
from sips.models import SIPMissingRate, SIPPlan, SIPReconciliation
from transactions.models import Transaction


def deduction_rows(user_id: int) -> models.QuerySet[Transaction]:
    """A plan link alone is not a debit. Match the book, instrument and channel as well."""
    return Transaction.objects.filter(
        user_id=user_id,
        source=Transaction.Source.SIP,
        venue=Transaction.Venue.OTC,
        type=Transaction.Type.BUY,
        sip_plan__user_id=user_id,
        asset_id=models.F("sip_plan__asset_id"),
        channel_id=models.F("sip_plan__channel_id"),
    )


def deductions(plan: SIPPlan) -> models.QuerySet[Transaction]:
    """Read all outcomes for one plan, including failed and voided dates for deduplication."""
    return deduction_rows(plan.user_id).filter(sip_plan=plan)


def sip_plan_rows(user: User) -> models.QuerySet[SIPPlan]:
    """Load only this book's plans, with the same facts for list and write responses."""
    plans = SIPPlan.objects.filter(user=user, channel__user=user)
    debits = deduction_rows(user.pk).only(
        "sip_plan_id",
        "status",
        "trade_date",
        "failed_on",
        "effective_application_date",
        "confirmed_amount",
    )
    return plans.select_related("asset", "channel__preset").prefetch_related(
        "asset__rules",
        "past_schedules",
        "fx_skips",
        models.Prefetch(
            "transactions", queryset=debits.order_by().prefetch_related("status_changes")
        ),
    )


def _resolve_last_skip(
    plan: SIPPlan, history: PlanHistory, today: date
) -> tuple[Schedule | None, Period | None]:
    """构建当前排期，并从当前及历史版本中找出最近一次休市跳过的期次。"""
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
    return current, last_skip


def _resolve_fx_skip(
    plan: SIPPlan, history: PlanHistory, today: date, last_skip: Period | None
) -> tuple[Period | None, date]:
    """按原定日比较缺汇与休市记录，按实际执行日确定下次扣款的预测起点。"""
    for missed in plan.fx_skips.all():
        if last_skip and missed.scheduled <= last_skip.scheduled:
            break
        if missed.execution > today or missed.execution in history.dates:
            continue
        # 当天已尝试的扣款不再预告，历史补扣仍可按原执行日重试。
        forecast_from = today + ONE_DAY if missed.execution == today and today < date.max else today
        return Period(missed.scheduled, None, "fx_unavailable"), forecast_from
    return last_skip, today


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
        current, last_skip = _resolve_last_skip(plan, history, today)
        last_skip, forecast_from = _resolve_fx_skip(plan, history, today, last_skip)
        upcoming = current.next_period(forecast_from) if current else None
        return cls(
            plan,
            history,
            upcoming,
            current.current_postponement(today, upcoming) if current else None,
            last_skip,
            bool(current and last_skip and current.shows_skip(last_skip, today)),
        )


def plan_rows(
    user: User,
    today: date,
    *,
    asset_code: str | None = None,
    channel_id: int | None = None,
    create_request_id: UUID | None = None,
) -> list[PlanRow]:
    """Sort the entire filtered set before slicing the requested page."""
    plans = sip_plan_rows(user)
    if asset_code:
        plans = plans.filter(asset__code=asset_code)
    if channel_id:
        plans = plans.filter(channel_id=channel_id)
    if create_request_id:
        plans = plans.filter(create_request_id=create_request_id)
    status_order = {status: i for i, status in enumerate(SIPPlan.Status.values)}
    return sorted(
        (PlanRow.from_plan(plan, today) for plan in plans),
        key=lambda row: (
            status_order[row.plan.status],
            row.next_deduction_date is None,
            row.next_deduction_date,
            row.plan.pk,
        ),
    )


def plan_row(user: User, pk: int, today: date) -> PlanRow:
    """Reload database-tracked terms and use the same projection as the plan list."""
    return PlanRow.from_plan(sip_plan_rows(user).get(pk=pk), today)


def reconciliations_for(order: Transaction) -> models.QuerySet[SIPReconciliation]:
    """Only statements where both the original and replacement belong to the same owner."""
    return (
        SIPReconciliation.objects.filter(
            Q(change__transaction=order) | Q(reviewed_replacement=order),
            reviewed_replacement__user_id=order.user_id,
            change__transaction__user_id=order.user_id,
        )
        .select_related("change")
        .order_by("occurred_at", "pk")
    )


def usd_rate_dates(user: User, today: date) -> set[date]:
    """Prepare the next USD debit and earlier executions still blocked by a missing rate."""
    plans = SIPPlan.objects.filter(
        user=user, channel__user=user, asset__currency=Asset.Currency.USD
    )
    # A first debit needs a quote before it can create any holdings. The next
    # scheduled run is in the morning, before the new ECB release.
    active = plans.filter(status=SIPPlan.Status.ACTIVE, asset__status=Asset.Status.NORMAL).exclude(
        end_type=SIPPlan.EndType.BY_DATE, end_date__lt=today
    )
    days = {today} if active.exists() else set()
    booked = deduction_rows(user.pk).filter(
        sip_plan_id=OuterRef("plan_id"), trade_date=OuterRef("execution")
    )
    missed = SIPMissingRate.objects.filter(plan__in=plans, execution__lte=today).exclude(
        Exists(booked)
    )
    days.update(missed.order_by().values_list("execution", flat=True).distinct())
    return days
