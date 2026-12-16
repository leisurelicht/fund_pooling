"""Validate a plan-linked debit and close a plan only after actual confirmations."""

from datetime import date
from typing import Any

from django.contrib.auth.models import User
from django.db.models import Exists, OuterRef
from rest_framework.exceptions import ValidationError

from market_data.models import Asset
from sips.models import SIPMissingRate, SIPPlan
from sips.quota import confirmed_target_reached, quota_full
from transactions.domain.ledger_writes import LedgerConflict
from transactions.models import Transaction


def check_deduction(plan: SIPPlan, day: date) -> None:
    """Deduplicate all platform outcomes before reserving one more installment."""
    existing = (
        plan.transactions.select_for_update()
        .filter(trade_date=day, user_id=plan.user_id)
        .order_by("pk")
        .first()
    )
    if existing:
        recoverable = existing.restorable_void_id() is not None
        action = "请在原笔选择「恢复为待确认」" if recoverable else "请查看已有流水"
        raise LedgerConflict(
            {
                "detail": f"该计划当日已有流水 #{existing.pk}，{action}",
                "transaction_id": str(existing.pk),
                "action": "restore" if recoverable else "view",
            }
        )
    if day < plan.start_date:
        raise ValidationError({"trade_date": "实扣日早于计划开始日"})
    if plan.end_type == SIPPlan.EndType.BY_DATE and plan.end_date and day > plan.end_date:
        raise ValidationError({"trade_date": "实扣日晚于计划截止日"})
    if quota_full(plan):
        raise LedgerConflict("该计划的已确认及待确认期数已占满名额，请核对已有流水")


def lock_plan(user: User, asset: Asset, data: dict[str, Any]) -> SIPPlan | None:
    """Acquire the plan after its owner and before reading or locking any deductions."""
    if not (plan_id := data.pop("sip_plan_id", None)):
        return None
    plan = (
        SIPPlan.objects.select_for_update()
        .filter(pk=plan_id, user=user, asset=asset, channel_id=data["channel_id"])
        .first()
    )
    if plan is None:
        raise ValidationError({"sip_plan_id": "请选择本账本中与资产、渠道相符的计划"})
    return plan


def finish_plan(plan: SIPPlan | None) -> None:
    """Close a count-limited plan once actual completed installments reach its target."""
    if plan and plan.status != SIPPlan.Status.ENDED and confirmed_target_reached(plan):
        plan.status = SIPPlan.Status.ENDED
        plan.save(update_fields=["status", "updated_at"])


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
    booked = Transaction.objects.filter(
        user=user, sip_plan_id=OuterRef("plan_id"), trade_date=OuterRef("execution")
    )
    missed = SIPMissingRate.objects.filter(plan__in=plans, execution__lte=today).exclude(
        Exists(booked)
    )
    days.update(missed.order_by().values_list("execution", flat=True).distinct())
    return days
