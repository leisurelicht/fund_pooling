"""Post a manual ledger entry or backfill a plan-linked debit under the owner lock."""

from datetime import date
from typing import Any
from uuid import UUID

from django.contrib.auth.models import User

from channels.models import UserChannel
from core.errors import ConflictError, InvalidInputError
from sips.services.deductions import book_deduction, check_deduction, lock_plan
from transactions.domain.entry import ACTION_TYPES, validate_entry
from transactions.domain.ledger import first_posting_date, load_ledger
from transactions.domain.ledger_writes import notify_ledger_change, validate_share_history
from transactions.models import Transaction


def existing_entry(user: User, kind: str, key: UUID | None) -> Transaction | None:
    """Check the minimal request identity before validating potentially changed facts."""
    if not key:
        return None
    return Transaction.objects.filter(user=user, client_request_id=key, type=kind).first()


def create_entry(user: User, fields: dict[str, Any]) -> Transaction:
    """Reserve units and validate the affected holding through its last known event."""
    rows = Transaction.objects.filter(user=user)
    data = validate_entry(fields.copy())
    asset = data.pop("asset_code")
    plan = lock_plan(user, asset, data["channel_id"], data.pop("sip_plan_id", None))
    channel = UserChannel.objects.filter(user=user, pk=data.pop("channel_id")).first()
    if channel is None or (
        channel.is_archived and plan is None and data["type"] not in ACTION_TYPES
    ):
        raise InvalidInputError(
            {"channel_id": "请选择本账本可用的渠道，归档渠道仅用于历史持仓操作或定投补记"}
        )
    if plan:
        check_deduction(plan, data["trade_date"])
    if (
        data["type"] == Transaction.Type.OPENING_BALANCE
        and rows.filter(type=data["type"], asset=asset, channel=channel, venue=data["venue"])
        .exclude(status=Transaction.Status.VOIDED)
        .exists()
    ):
        raise ConflictError("该持仓已有初始持仓，请查看已有流水")
    order = (
        book_deduction(plan, **data)
        if plan
        else rows.create(user=user, asset=asset, channel=channel, **data)
    )
    if data["type"] in (*ACTION_TYPES, Transaction.Type.SELL):
        validate_share_history(load_ledger(user, date.max, asset=asset), order)
    notify_ledger_change(user.pk, first_posting_date(order))
    return order
