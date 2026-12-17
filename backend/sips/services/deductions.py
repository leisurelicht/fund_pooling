"""Validate a plan-linked debit and close a plan only after actual confirmations."""

from datetime import date
from typing import Any

from django.contrib.auth.models import User

from core.errors import ConflictError, InvalidInputError
from market_data.models import Asset
from sips.domain.cycle import DueDeduction
from sips.models import SIPPlan
from sips.queries import deductions
from sips.services.quota import assign_slot, confirmed_target_reached, quota_full
from transactions.models import Transaction


def check_deduction(plan: SIPPlan, day: date) -> None:
    """Deduplicate all platform outcomes before reserving one more installment."""
    existing = (
        deductions(plan)
        .select_for_update(of=("self",))
        .filter(trade_date=day)
        .order_by("pk")
        .first()
    )
    if existing:
        recoverable = existing.restorable_void_id() is not None
        action = "请在原笔选择「恢复为待确认」" if recoverable else "请查看已有流水"
        raise ConflictError(
            {
                "detail": f"该计划当日已有流水 #{existing.pk}，{action}",
                "transaction_id": str(existing.pk),
                "action": "restore" if recoverable else "view",
            }
        )
    if day < plan.start_date:
        raise InvalidInputError({"trade_date": "实扣日早于计划开始日"})
    if plan.end_type == SIPPlan.EndType.BY_DATE and plan.end_date and day > plan.end_date:
        raise InvalidInputError({"trade_date": "实扣日晚于计划截止日"})
    if quota_full(plan):
        raise ConflictError("该计划的已确认及待确认期数已占满名额，请核对已有流水")


def lock_plan(user: User, asset: Asset, channel_id: int, plan_id: int | None) -> SIPPlan | None:
    """Acquire the plan after its owner and before reading or locking any deductions."""
    if not plan_id:
        return None
    plan = (
        SIPPlan.objects.select_for_update()
        .filter(pk=plan_id, user=user, asset=asset, channel_id=channel_id)
        .first()
    )
    if plan is None:
        raise InvalidInputError({"sip_plan_id": "请选择本账本中与资产、渠道相符的计划"})
    return plan


def finish_plan(plan: SIPPlan | None) -> None:
    """Close a count-limited plan once actual completed installments reach its target."""
    if plan and plan.status != SIPPlan.Status.ENDED and confirmed_target_reached(plan):
        plan.status = SIPPlan.Status.ENDED
        plan.save(update_fields=["status", "updated_at"])


def book_deduction(
    plan: SIPPlan, *, automatic: DueDeduction | None = None, **fields: Any
) -> Transaction:
    """Book a checked deduction and its slot together under the owner's and plan's locks."""
    order = Transaction.objects.create(
        user_id=plan.user_id,
        asset_id=plan.asset_id,
        channel_id=plan.channel_id,
        sip_plan=plan,
        source=Transaction.Source.SIP,
        **fields,
    )
    assign_slot(plan, order, automatic=automatic)
    return order
