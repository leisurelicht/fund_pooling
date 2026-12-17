"""Create or edit plans under the owner lock without changing already booked orders."""

from datetime import date, datetime
from typing import Any
from uuid import UUID

from django.contrib.auth.models import User

from channels.models import UserChannel
from core.errors import ConflictError, InvalidInputError, MissingRecordError
from core.idempotency import fingerprint
from market_data.models import Asset
from sips.domain.terms import plan_terms
from sips.models import SIPPlan
from sips.services.quota import confirmed_target_reached


def create_plan(user: User, values: dict[str, Any], key: UUID | None) -> tuple[SIPPlan, bool]:
    """Replay an existing intent before checking current availability of its asset or channel."""
    fields = plan_terms(values)
    signature = fingerprint(fields) if key else ""
    if key:
        prior = SIPPlan.objects.filter(user=user, create_request_id=key).first()
        if prior:
            if prior.create_fingerprint != signature:
                raise ConflictError("该次新建请求已经保存，请重新核对计划")
            return prior, False
    asset = Asset.objects.select_for_update().filter(code=fields.pop("asset_code")).first()
    if asset is None or asset.status == Asset.Status.LIQUIDATED:
        raise InvalidInputError({"asset_code": "请选择尚未清盘的资产"})
    channel = UserChannel.objects.filter(
        pk=fields.pop("channel_id"), user=user, is_archived=False
    ).first()
    if channel is None:
        raise InvalidInputError({"channel_id": "请选择当前账本中未归档的渠道"})
    plan = SIPPlan.objects.create(
        user=user,
        asset=asset,
        channel=channel,
        create_request_id=key,
        create_fingerprint=signature,
        **fields,
    )
    return plan, True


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
