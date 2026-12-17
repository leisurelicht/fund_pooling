"""Book redemption fills, release remaining shares and replay the original keyed result."""

from datetime import date
from decimal import ROUND_HALF_UP, Decimal, localcontext
from typing import Any
from uuid import uuid4

from django.db.models import Prefetch

from core.errors import ConflictError, InvalidInputError
from core.idempotency import fingerprint
from transactions.domain.amounts import checked_decimal
from transactions.domain.applications import checked_day
from transactions.domain.entry import validate_fx
from transactions.domain.ledger import CENT, ZERO
from transactions.models import RedemptionCancellation, RedemptionReceipt, Transaction
from transactions.services.locking import check_version

PENDING, CONFIRMED = Transaction.Status.PENDING, Transaction.Status.CONFIRMED
Remainder = RedemptionReceipt.Remainder


def existing_redemption(
    order: Transaction, data: dict[str, Any]
) -> tuple[Transaction, date] | None:
    """Replay the accepted result before checking the current balance or application version."""
    key = data.get("client_request_id")
    if not key:
        return None
    cancellation = getattr(order, "remainder_cancellation", None)
    if cancellation and cancellation.client_request_id == key:
        if (
            data["outcome"] == "cancel_remainder"
            and data.get("cancelled_on") == cancellation.cancelled_on
        ):
            return order, cancellation.cancelled_on
        raise ConflictError("该回单幂等键已用于不同结果")
    receipt = order.receipts.filter(client_request_id=key).first()
    if not receipt:
        return None
    if receipt.request_fingerprint != fingerprint(data):
        raise ConflictError("该回单幂等键已用于不同结果")
    # A retry after another fill or a cancellation must return the balance and version
    # produced by this receipt, without making such an old version writable again.
    as_posted = Transaction.objects.prefetch_related(
        Prefetch("receipts", queryset=RedemptionReceipt.objects.filter(pk__lte=receipt.pk)),
        Prefetch("remainder_cancellation", queryset=RedemptionCancellation.objects.none()),
    ).get(pk=order.pk)
    fills = list(as_posted.receipts.all())
    summarize_fills(as_posted, fills)
    as_posted.status = PENDING if receipt.remainder == Remainder.DEFER else CONFIRMED
    as_posted.confirm_date = receipt.confirm_date if as_posted.status == CONFIRMED else None
    as_posted.updated_at = receipt.result_version
    return as_posted, receipt.confirm_date


def summarize_fills(order: Transaction, fills: list[RedemptionReceipt]) -> None:
    """Project totals and a shared execution NAV onto the application when posting or retrying."""
    prices = {r.nav for r in fills}
    order.nav = next(iter(prices)) if len(prices) == 1 else None
    order.amount = checked_decimal(sum((r.amount for r in fills), ZERO))
    order.net_proceeds = checked_decimal(sum((r.net_proceeds for r in fills), ZERO))
    fees = [r.fee for r in fills if r.fee is not None]
    order.fee = checked_decimal(sum(fees, ZERO), digits=12) if len(fees) == len(fills) else None


def cancel_balance(
    order: Transaction, data: dict[str, Any], fills: list[RedemptionReceipt], remaining: Decimal
) -> date:
    """Release the unfilled balance as of the cancellation date, keeping each receipt intact."""
    if not fills or fills[-1].remainder != Remainder.DEFER or remaining <= 0:
        raise ConflictError("仅有延期余量的赎回可登记取消")
    check_version(order, data, required=True)
    day = checked_day(data, "cancelled_on", fills[-1].confirm_date)
    RedemptionCancellation.objects.create(
        transaction=order,
        cancelled_on=day,
        released_shares=remaining,
        client_request_id=data["client_request_id"],
    )
    summarize_fills(order, fills)
    order.status, order.confirm_date = CONFIRMED, fills[-1].confirm_date
    order.save()
    return day


def settled_money(
    shares: Decimal, nav: Decimal, fee: Decimal | None, net: Decimal | None
) -> tuple[Decimal, Decimal]:
    """Prefer the reported net; otherwise calculate it with a known fee and cent rounding."""
    with localcontext() as context:
        context.prec = 50
        gross = (shares * nav).quantize(CENT, ROUND_HALF_UP)
    checked_decimal(gross)
    if net is None:
        if fee is None:
            raise InvalidInputError({"net_proceeds": "请填写净赎回款或本次赎回费"})
        net = gross - fee
    if net < 0:
        raise InvalidInputError({"net_proceeds": "净赎回款不能为负数"})
    return gross, net


def add_fill(
    order: Transaction, data: dict[str, Any], fills: list[RedemptionReceipt], remaining: Decimal
) -> date:
    """Book the platform fill and close or reserve the rest of the original application."""
    shares = data.get("shares", remaining)
    partial = shares < remaining
    check_version(order, data, required=partial or bool(fills))
    if shares <= 0 or shares > remaining:
        raise InvalidInputError({"shares": "本次成交份额须为正数且不超过待办理份额"})
    action = data.get("remainder_action")
    if bool(action) != partial:
        raise InvalidInputError({"remainder_action": "仅部分成交须选择余量取消或延期"})
    if fills and "effective_application_date" in data:
        raise InvalidInputError({"effective_application_date": "仅首次成交可核对有效申请日"})
    effective = data.get("effective_application_date", order.effective_application_date)
    day = checked_day(
        data,
        "confirm_date",
        max(effective or order.trade_date, fills[-1].confirm_date if fills else date.min),
    )
    nav = data.get("nav", None if fills else order.nav)
    if nav is None or nav <= 0:
        raise InvalidInputError({"nav": "请填写本次成交净值"})
    fee = data.get("fee", None if partial or fills else order.fee)
    gross, net = settled_money(shares, nav, fee, data.get("net_proceeds"))
    conversion: dict[str, Any] = {"fx_rate": data.get("fx_rate", None if fills else order.fx_rate)}
    validate_fx(order.asset, conversion)
    fill = RedemptionReceipt(
        transaction=order,
        confirm_date=day,
        nav=nav,
        shares=shares,
        amount=gross,
        fee=fee,
        net_proceeds=net,
        fx_rate=conversion["fx_rate"],
        remainder=action or Remainder.COMPLETE,
        client_request_id=data.get("client_request_id") or uuid4(),
        request_fingerprint=fingerprint(data),
    )
    summarize_fills(order, [*fills, fill])
    order.effective_application_date = effective
    if not fills and not partial:
        order.fx_rate = conversion["fx_rate"]
    order.status = PENDING if action == Remainder.DEFER else CONFIRMED
    order.confirm_date = day if order.status == CONFIRMED else None
    order.save()
    fill.result_version = order.updated_at
    fill.save()
    return day


def unkeyed_full_retry(
    order: Transaction, data: dict[str, Any], fills: list[RedemptionReceipt]
) -> date:
    """An unkeyed retry can only refer to a single full execution."""
    if (
        data["outcome"] == "confirmed"
        and "client_request_id" not in data
        and not data.get("remainder_action")
        and len(fills) == 1
        and fills[0].remainder == Remainder.COMPLETE
    ):
        facts = {
            "shares": order.shares,
            "nav": order.nav,
            "fee": order.fee,
            "net_proceeds": order.net_proceeds,
            "fx_rate": order.fx_rate,
            "effective_application_date": order.effective_application_date,
        }
        if (
            order.confirm_date
            and data.get("confirm_date") == order.confirm_date
            and all(data[k] == v for k, v in facts.items() if k in data)
        ):
            return order.confirm_date
    raise ConflictError("原申请已结案，请核对已登记的结果")


def redeem(order: Transaction, data: dict[str, Any]) -> date:
    """Settle or cancel only shares still reserved by this application."""
    fills = list(order.receipts.all())
    if order.status == CONFIRMED:
        return unkeyed_full_retry(order, data, fills)
    remaining = (order.shares or ZERO) - sum((r.shares for r in fills), ZERO)
    if data["outcome"] == "cancel_remainder":
        return cancel_balance(order, data, fills, remaining)
    return add_fill(order, data, fills, remaining)
