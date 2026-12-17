"""单日定投批处理。每个计划独立提交，失败后可以按同一执行日重跑。"""

from collections import Counter
from datetime import date, datetime, time

from django.contrib.auth.models import User
from django.db import DatabaseError
from django.db.models import QuerySet
from django.utils import timezone

from accounts.locks import locked_book
from core.errors import InvalidInputError
from market_data.calendar import SHANGHAI
from market_data.models import Asset
from market_data.models.fx import rate_on
from sips.domain.history import PlanHistory
from sips.domain.schedule import Schedule
from sips.models import SIPPlan
from sips.queries import sip_plan_rows
from sips.services.deductions import book_deduction
from sips.services.quota import HistoricalSlotTakenError
from transactions.domain.applications import effective_date_from_submission
from transactions.domain.ledger_writes import notify_ledger_change
from transactions.models import Transaction

# Historical reruns have the same submission time as the Shanghai cron job.
SIP_SUBMISSION_TIME = time(9)


def expired_plans(day: date) -> QuerySet[SIPPlan]:
    """到期结束包含已暂停的计划，截止日当天仍可扣款。"""
    return SIPPlan.objects.filter(
        status__in=[SIPPlan.Status.ACTIVE, SIPPlan.Status.PAUSED],
        end_type=SIPPlan.EndType.BY_DATE,
        end_date__lt=day,
    )


def expire(user_id: int, plan_id: int, day: date) -> str:
    """先锁账本，在更新计划时再次核实截止日和状态，保留所有已生成流水。"""
    with locked_book(user_id) as user:
        changed = (
            expired_plans(day)
            .filter(pk=plan_id, user=user)
            .update(
                status=SIPPlan.Status.ENDED,
                updated_at=timezone.now(),
            )
        )
        return "ended" if changed else "skipped"


def generate(user_id: int, plan_id: int, day: date) -> str:
    """串行复查资格、已有实扣和剩余名额，全额预占或保留缺汇率的原期。"""
    with locked_book(user_id) as user:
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
        # A missing rate can outlive a plan edit. Use that period's initial amount.
        amount = next(
            (
                missed.amount
                for missed in plan.fx_skips.all()
                if missed.scheduled == due.period.scheduled and missed.execution == day
            ),
            plan.amount,
        )
        if amount <= 0:
            raise InvalidInputError("每期扣款金额必须大于零")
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
        notify_ledger_change(user_id, day)
        return "created"


def run_schedule(day: date) -> tuple[Counter[str], list[str]]:
    """End expired plans first and isolate each plan's failure from the rest of the batch."""
    errors: list[str] = []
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
            except (DatabaseError, InvalidInputError) as exc:
                counts["errors"] += 1
                errors.append(f"计划 #{plan_id} 失败：{exc}")
    return counts, errors
