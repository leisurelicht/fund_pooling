"""Apply a platform outcome and check all later settlements while the book is locked."""

from datetime import date
from typing import Any

from core.errors import ConflictError, InvalidInputError
from sips.models import SIPPlan
from sips.services.deductions import finish_plan
from sips.services.quota import release_slot
from transactions.domain.applications import checked_day, starts_pending
from transactions.domain.ledger import ZERO, load_ledger
from transactions.domain.ledger_writes import notify_ledger_change, validate_share_history
from transactions.models import Transaction, TransactionStatusChange
from transactions.services.locking import check_version
from transactions.services.redemption import existing_redemption, redeem

PENDING, CONFIRMED = Transaction.Status.PENDING, Transaction.Status.CONFIRMED


def fail_order(order: Transaction, data: dict[str, Any]) -> date:
    """Keep the original payment or reserved units and date a zero-fill outcome."""
    if order.status == Transaction.Status.FAILED:
        if order.failed_on and order.failed_on == data.get("failed_on"):
            return order.failed_on
        raise ConflictError("已登记不同的失败日期")
    if order.status != PENDING or order.receipts.exists():
        raise ConflictError("已有成交，不能登记整笔失败")
    check_version(order, data, required=False)
    day = checked_day(data, "failed_on", order.trade_date)
    release = release_slot(order)
    if release.slot:
        TransactionStatusChange.objects.create(
            transaction=order,
            previous_status=PENDING,
            new_status=Transaction.Status.FAILED,
            quota_slot=release.slot,
            released_capacity=release.capacity,
        )
    order.failed_on, order.status = day, Transaction.Status.FAILED
    order.confirm_date, order.nav, order.fee = None, None, ZERO
    if order.type == Transaction.Type.BUY:
        if not order.amount or order.amount <= 0:
            raise InvalidInputError("只有已实扣的申购可以登记失败")
        order.shares, order.confirmed_amount = None, ZERO
    else:
        order.amount, order.net_proceeds = ZERO, ZERO
    order.save()
    return day


def confirm_buy(order: Transaction, data: dict[str, Any], plan: SIPPlan | None) -> date:
    """Accept one inclusive subscription amount, leaving the original debit intact."""
    amount = data.get("confirmed_amount", order.amount)
    fee = data.get("fee", order.fee)
    shares, nav = data.get("shares", order.shares), data.get("nav", order.nav)
    effective = data.get("effective_application_date", order.effective_application_date)
    if order.status == CONFIRMED:
        prior = (
            order.confirmed_amount,
            order.fee,
            order.shares,
            order.nav,
            order.effective_application_date,
            order.confirm_date,
        )
        if order.confirm_date is None or prior != (
            amount,
            fee,
            shares,
            nav,
            effective,
            data.get("confirm_date"),
        ):
            raise ConflictError("该申购已登记其他成交结果")
        return order.confirm_date
    check_version(order, data, required=False)
    day = checked_day(data, "confirm_date", effective or order.trade_date)
    missing = {
        k: f"请填写{label}"
        for k, val, label in [("shares", shares, "平台实际份额"), ("nav", nav, "成交净值")]
        if not val or val <= 0
    }
    if missing:
        raise InvalidInputError(missing)
    if amount is None or not order.amount or not ZERO < amount <= order.amount:
        raise InvalidInputError({"confirmed_amount": "含费确认金额须大于零且不超过实扣金额"})
    if fee is None or not ZERO <= fee < amount:
        raise InvalidInputError({"fee": "申购费须为非负数且小于含费确认金额"})
    order.confirmed_amount, order.shares, order.nav, order.fee = amount, shares, nav, fee
    order.confirm_date, order.effective_application_date, order.status = day, effective, CONFIRMED
    order.save()
    finish_plan(plan)
    return day


def record_outcome(order: Transaction, data: dict[str, Any], plan: SIPPlan | None) -> date:
    """Dispatch a validated result with all locks held."""
    if data["outcome"] == "failed":
        return fail_order(order, data)
    if order.status == Transaction.Status.FAILED:
        raise ConflictError("原申请已登记整笔失败")
    if order.type == Transaction.Type.BUY:
        if data["outcome"] == "cancel_remainder":
            raise InvalidInputError("仅延期赎回可登记余量取消")
        return confirm_buy(order, data, plan)
    return redeem(order, data)


def require_confirmable(order: Transaction) -> None:
    """Check the locked transaction before accepting platform inputs."""
    if order.status == Transaction.Status.VOIDED or not starts_pending(order.venue, order.type):
        raise InvalidInputError("仅可办理未作废的场外申请")


def confirm_order(
    order: Transaction, plan: SIPPlan | None, data: dict[str, Any]
) -> tuple[Transaction, date | None]:
    """Validate reservations on their real dates and only flag changes to daily totals."""
    repeat = existing_redemption(order, data)
    changed = not repeat and order.status == PENDING
    if repeat:
        order, day = repeat
    else:
        original_start = order.share_history_start
        day = record_outcome(order, data, plan)
        if changed:
            validate_share_history(
                load_ledger(order.user, date.max, asset=order.asset),
                order,
                since=min(original_start, order.share_history_start, day),
            )
        order.refresh_from_db()
    if order.type == Transaction.Type.SELL and data["outcome"] != "confirmed":
        # Releasing an unfilled balance changes availability, not settled units or proceeds.
        return order, None
    if changed:
        notify_ledger_change(order.user_id, day)
    return order, day
