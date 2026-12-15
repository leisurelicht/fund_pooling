"""在上海业务日的实际执行日生成定投实扣，每次只处理一个日期。"""

from collections import Counter
from datetime import date, datetime, time
from typing import Any

from django.contrib.auth.models import User
from django.core.management.base import BaseCommand, CommandError, CommandParser
from django.db import DatabaseError, transaction
from django.db.models import QuerySet
from django.utils import timezone

from portfolio.domain.applications import effective_date_from_submission
from portfolio.domain.ledger_writes import lock_book
from portfolio.domain.sip_quota import HistoricalSlotTakenError, book_deduction
from portfolio.domain.sips import PlanHistory, Schedule, sip_plan_rows
from portfolio.domain.valuation import SHANGHAI
from portfolio.models import Asset, SIPPlan, Transaction
from portfolio.models.fx import rate_on

# Historical reruns have the same submission time as the Shanghai cron job.
SIP_SUBMISSION_TIME = time(9)


def expired_plans(day: date) -> QuerySet[SIPPlan]:
    """到期结束包含已暂停的计划，截止日当天仍可扣款。"""
    return SIPPlan.objects.filter(
        status__in=[SIPPlan.Status.ACTIVE, SIPPlan.Status.PAUSED],
        end_type=SIPPlan.EndType.BY_DATE,
        end_date__lt=day,
    )


@transaction.atomic
def expire(user_id: int, plan_id: int, day: date) -> str:
    """先锁账本，在更新计划时再次核实截止日和状态，保留所有已生成流水。"""
    lock_book(user_id)
    changed = (
        expired_plans(day)
        .filter(pk=plan_id, user_id=user_id)
        .update(
            status=SIPPlan.Status.ENDED,
            updated_at=timezone.now(),
        )
    )
    return "ended" if changed else "skipped"


@transaction.atomic
def generate(user_id: int, plan_id: int, day: date) -> str:
    """串行复查资格、已有实扣和剩余名额，全额预占或保留缺汇率的原期。"""
    user = lock_book(user_id)
    if not SIPPlan.objects.select_for_update().filter(pk=plan_id, user=user).first():
        return "skipped"
    plan = (
        sip_plan_rows(user)
        .filter(
            pk=plan_id,
            status=SIPPlan.Status.ACTIVE,
            start_date__lte=day,
            asset__status=Asset.Status.NORMAL,
        )
        .first()
    )
    if plan is None:
        return "skipped"
    schedule = Schedule.for_plan(
        plan,
        plan.asset.market,
        PlanHistory.read(plan, day),
        {w.ended_at: w for w in plan.past_schedules.all()},
    )
    due = schedule.deduction_on(day) if schedule else None
    if due is None:
        return "skipped"
    if Transaction.objects.filter(sip_plan=plan, trade_date=day).exists():
        return "skipped"
    # A missing rate can outlive a plan edit. Use that period's initial
    # amount unless this is a legacy observation without an amount.
    amount = next(
        (
            missed.amount
            for missed in plan.fx_skips.all()
            if missed.scheduled == due.period.scheduled
            and missed.execution == day
            and missed.amount is not None
        ),
        plan.amount,
    )
    if amount <= 0:
        raise CommandError("每期扣款金额必须大于零")
    rate = rate_on(plan.asset.currency, day)
    if rate is None:
        plan.fx_skips.get_or_create(
            scheduled=due.period.scheduled, execution=day, defaults={"amount": amount}
        )
        return "fx_unavailable"
    book_deduction(
        plan,
        automatic=due,
        trade_date=day,
        effective_application_date=effective_date_from_submission(
            plan.asset, datetime.combine(day, SIP_SUBMISSION_TIME, SHANGHAI), scheduled=True
        ),
        amount=amount,
        fx_rate=rate,
        type=Transaction.Type.BUY,
        venue=Transaction.Venue.OTC,
        status=Transaction.Status.PENDING,
    )
    return "created"


class Command(BaseCommand):
    """每日结束已过截止日的计划，再按原周期生成当天扣款。"""

    help = "结束过期定投计划，按执行日及账本实际名额生成待确认扣款"

    def add_arguments(self, parser: CommandParser) -> None:
        """可用指定交易日运行同一套调度。"""
        parser.add_argument("--date", type=date.fromisoformat, help="执行日期 YYYY-MM-DD，默认今天")

    def handle(self, **options: Any) -> None:
        """分计划提交；中断后对同一日期重跑即可。"""
        day = options["date"] or timezone.localdate(timezone=SHANGHAI)
        counts: Counter[str] = Counter()
        active = SIPPlan.objects.filter(status=SIPPlan.Status.ACTIVE, start_date__lte=day)
        for candidates, process in ((expired_plans(day), expire), (active, generate)):
            rows = candidates.order_by("user_id", "pk").values_list("user_id", "pk")
            for user_id, plan_id in rows.iterator():
                try:
                    counts[process(user_id, plan_id, day)] += 1
                except HistoricalSlotTakenError:
                    counts["skipped"] += 1
                except User.DoesNotExist:
                    continue  # 发现候选后整个账本已被删除。
                except (DatabaseError, CommandError) as exc:
                    counts["errors"] += 1
                    self.stderr.write(f"计划 #{plan_id} 失败：{exc}")
        summary = (
            f"{day} 结束 {counts['ended']}，生成 {counts['created']}，"
            f"缺汇率 {counts['fx_unavailable']}，跳过 {counts['skipped']}"
        )
        if counts["errors"]:
            raise CommandError(f"{summary}，失败 {counts['errors']}")
        self.stdout.write(summary)
