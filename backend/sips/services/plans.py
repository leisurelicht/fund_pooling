"""Edit plans under the owner lock without changing already booked orders."""

from datetime import date, datetime
from typing import Any

from django.contrib.auth.models import User

from core.errors import ConflictError, InvalidInputError, MissingRecordError
from sips.domain.terms import plan_terms
from sips.models import SIPPlan
from sips.services.quota import confirmed_target_reached


def plan_for_update(user: User, pk: int) -> SIPPlan:
    """Lock the owned plan after the book, before interpreting partial edits."""
    try:
        return SIPPlan.objects.select_for_update(of=("self",)).get(
            pk=pk, user=user, channel__user=user
        )
    except SIPPlan.DoesNotExist as exc:
        raise MissingRecordError("找不到该定投计划") from exc


def set_sip_status(plan: SIPPlan, target: str, today: date) -> None:
    """Apply a status-only PATCH to the locked, nonterminal plan."""
    fields = ["status", "updated_at"]
    if target == SIPPlan.Status.ACTIVE:
        if plan.end_type == SIPPlan.EndType.BY_DATE and plan.end_date and plan.end_date < today:
            raise InvalidInputError({"detail": "已过计划截止日，无法恢复"})
        if confirmed_target_reached(plan):
            raise InvalidInputError({"detail": "已确认期数达到目标，无法恢复"})
        plan.last_resumed_on = today
        fields.append("last_resumed_on")
    plan.status = target
    plan.save(update_fields=fields)


def should_update_plan(
    plan: SIPPlan, reviewed: datetime | None, *, requested_status: str | None
) -> bool:
    """Check a retry before validating partial fields against a possibly different version."""
    if requested_status is not None:
        if plan.status == SIPPlan.Status.ENDED:
            raise InvalidInputError({"detail": "计划已结束，无法变更状态"})
        if requested_status == plan.status:
            return False
    if reviewed is not None and reviewed != plan.updated_at:
        raise ConflictError("计划已更新，请重新核对当前计划")
    if plan.status == SIPPlan.Status.ENDED:
        raise InvalidInputError({"detail": "已结束的计划不能修改"})
    return True


def update_plan(plan: SIPPlan, fields: dict[str, Any], today: date) -> None:
    """Apply only changes to future terms, leaving previous deductions intact."""
    if "status" in fields:
        set_sip_status(plan, fields["status"], today)
        return
    terms = plan_terms(fields, plan)
    changes = {k: v for k, v in terms.items() if getattr(plan, k) != v}
    if changes:
        target_changed = bool({"end_type", "end_count"} & changes.keys())
        for field, value in changes.items():
            setattr(plan, field, value)
        if target_changed and confirmed_target_reached(plan):
            plan.status = SIPPlan.Status.ENDED
            changes["status"] = plan.status
        plan.save(update_fields=[*changes, "updated_at"])
