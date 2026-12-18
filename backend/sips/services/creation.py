"""定投新建请求。登记、确认和放弃均在调用方的 locked_book 内执行。"""

from datetime import date, timedelta
from decimal import Decimal
from typing import Any
from uuid import UUID

from django.contrib.auth.models import User
from django.utils import timezone

from channels.models import UserChannel
from core.errors import ConflictError, InvalidInputError, MissingRecordError
from market_data.models import Asset
from sips.domain.terms import plan_terms
from sips.models import SIPCreateRequest, SIPPlan

REQUEST_TTL = timedelta(hours=24)


def _targets(user: User, terms: dict[str, Any]) -> tuple[Asset, UserChannel]:
    asset = Asset.objects.select_for_update().filter(code=terms["asset_code"]).first()
    if asset is None or asset.status == Asset.Status.LIQUIDATED:
        raise InvalidInputError({"asset_code": "请选择尚未清盘的资产"})
    channel = UserChannel.objects.filter(
        pk=terms["channel_id"], user=user, is_archived=False
    ).first()
    if channel is None:
        raise InvalidInputError({"channel_id": "请选择当前账本中未归档的渠道"})
    return asset, channel


def register_create(user: User, key: UUID, values: dict[str, Any]) -> tuple[SIPCreateRequest, bool]:
    """按规范化条款识别重试，不重开已关闭的请求，也不延长原有效期。"""
    terms = {
        name: str(value) if isinstance(value, (date, Decimal)) else value
        for name, value in plan_terms(values).items()
    }
    prior = SIPCreateRequest.objects.filter(user=user, key=key).first()
    if prior is not None:
        if prior.terms != terms:
            raise ConflictError("该请求已登记其他条款，请核对原请求")
        return prior, False
    asset, channel = _targets(user, terms)
    intent = SIPCreateRequest.objects.create(
        user=user,
        key=key,
        terms=terms,
        original_asset_id=asset.pk,
        asset_name=asset.name,
        currency=asset.currency,
        channel_name=channel.display_name,
        expires_at=timezone.now() + REQUEST_TTL,
    )
    return intent, True


def get_create_request(user: User, request_id: UUID) -> SIPCreateRequest:
    """只查当前账号。清空后旧编号不能重新登记或直接创建。"""
    try:
        return SIPCreateRequest.objects.get(user=user, pk=request_id)
    except SIPCreateRequest.DoesNotExist as exc:
        raise MissingRecordError("找不到该定投创建请求，请刷新后核对账本") from exc


def cancel_create(user: User, request_id: UUID) -> SIPCreateRequest:
    """重复放弃无副作用，已经完成时明确告知用户，保留原计划。"""
    intent = get_create_request(user, request_id)
    if intent.plan_id is not None:
        raise ConflictError("计划已创建，无法放弃该请求，请核对已建计划")
    if intent.status == SIPCreateRequest.Status.PENDING:
        intent.cancelled_at = timezone.now()
        intent.save(update_fields=["cancelled_at"])
    return intent


def _require_pending(intent: SIPCreateRequest) -> None:
    status = intent.status
    if status != SIPCreateRequest.Status.PENDING:
        raise ConflictError(f"该定投创建请求{status.label}，请重新登记")


def confirm_create(user: User, request_id: UUID) -> tuple[int, bool]:
    """只执行服务器保存的条款，提交与关联回执原子完成，重试返回原计划。"""
    intent = get_create_request(user, request_id)
    if intent.plan_id is not None:
        return intent.plan_id, False
    _require_pending(intent)
    terms = intent.terms.copy()
    asset, channel = _targets(user, terms)
    # 等待其他账本释放共享资产行锁期间，请求也可能到期。
    _require_pending(intent)
    if asset.pk != intent.original_asset_id or asset.currency != intent.currency:
        raise ConflictError("资产或计价币种已变更，请放弃原请求后重新登记")
    del terms["asset_code"], terms["channel_id"]
    plan = SIPPlan.objects.create(user=user, asset=asset, channel=channel, **terms)
    intent.plan = plan
    intent.save(update_fields=["plan"])
    return plan.pk, True
