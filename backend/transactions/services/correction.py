"""Correct or remove pending applications while preserving all later reservations."""

from collections.abc import Iterator
from contextlib import contextmanager
from datetime import date, datetime
from typing import Any

from core.errors import ConflictError, InvalidInputError
from transactions.domain.entry import validate_entry, validate_fill
from transactions.domain.ledger import ZERO, load_ledger
from transactions.domain.ledger_writes import notify_ledger_change, validate_share_history
from transactions.models import Transaction
from transactions.services.locking import check_version, locked_order

EDITABLE_FIELDS = (
    "trade_date",
    "venue",
    "amount",
    "shares",
    "nav",
    "fee",
    "fx_rate",
    "effective_application_date",
    "notes",
)


def require_unfilled(order: Transaction, *, deleting: bool) -> None:
    """Check the committed status and receipt history before interpreting a request."""
    if order.status == Transaction.Status.CONFIRMED:
        raise ConflictError(
            "已确认交易只能撤销，不能删除" if deleting else "已确认交易不能修改，请撤销后重录"
        )
    if order.status != Transaction.Status.PENDING:
        raise ConflictError("仅待确认交易可修改或删除")
    if order.receipts.exists():
        raise ConflictError("已有成交回单，不能整笔作废、修改或删除，请核对平台结果")
    if order.source == Transaction.Source.SIP:
        if deleting:
            raise ConflictError("定投生成的待确认交易只能作废，不能删除")
        if not (order.venue == Transaction.Venue.OTC and order.type == Transaction.Type.BUY):
            raise ConflictError("仅待确认场外定投买入可更正实扣金额")


@contextmanager
def editable_order(user_id: int, pk: int, *, deleting: bool) -> Iterator[Transaction]:
    """Reject protected receipts before reading the patch body or deletion headers."""
    with locked_order(user_id, pk) as (order, _):
        require_unfilled(order, deleting=deleting)
        yield order


def check_review(order: Transaction, version: datetime | None) -> None:
    """Reject a stale version only when the correction would actually change facts."""
    if version is not None:
        check_version(order, {"version": version}, required=False)


def corrections(order: Transaction, changes: dict[str, Any]) -> dict[str, Any]:
    """Validate partial input against the remaining fields on the locked application."""
    allowed = {"amount"} if order.source == Transaction.Source.SIP else set(EDITABLE_FIELDS)
    if not changes or changes.keys() - allowed:
        raise InvalidInputError(
            "定投仅可修改实扣金额"
            if order.source == Transaction.Source.SIP
            else "请仅提交允许修改的交易字段"
        )
    if order.source == Transaction.Source.SIP:
        validate_fill({"type": order.type, "fee": order.fee or ZERO, **changes}, otc=True)
        return changes
    if order.type not in (Transaction.Type.BUY, Transaction.Type.SELL):
        raise ConflictError("仅待确认买卖申请可修改")
    facts = {key: getattr(order, key) for key in EDITABLE_FIELDS}
    facts.update(changes)
    if facts["venue"] == Transaction.Venue.EXCHANGE:
        # A corrected exchange execution has no OTC platform application date.
        facts["effective_application_date"] = changes.get("effective_application_date")
    result = validate_entry(dict(facts, asset_code=order.asset, type=order.type))
    return {
        key: result[key] for key in (*EDITABLE_FIELDS, "status", "net_proceeds") if key in result
    }


def correct_order(
    order: Transaction, fields: dict[str, Any], version: datetime | None
) -> date | None:
    """Apply the correction and identify the first day whose frozen totals can change."""
    values = corrections(order, fields)
    changed = {key: value for key, value in values.items() if getattr(order, key) != value}
    old_day = order.trade_date
    if changed:
        check_review(order, version)
        for key, value in changed.items():
            setattr(order, key, value)
        order.save(update_fields=[*changed, "updated_at"])
        reservation_fields = {
            "trade_date",
            "effective_application_date",
            "shares",
            "venue",
            "status",
        }
        if order.type == Transaction.Type.SELL and reservation_fields.intersection(changed):
            # The old unfilled application only reserved units. Removing it can only
            # release them. Replay the replacement once, in its new venue and date order.
            validate_share_history(load_ledger(order.user, date.max, asset=order.asset), order)
    since = None
    if order.source == Transaction.Source.SIP or (
        order.type == Transaction.Type.BUY
        and {"trade_date", "fx_rate", "amount", "status"}.intersection(changed)
    ):
        since = min(old_day, order.trade_date)
    elif order.status == Transaction.Status.CONFIRMED:
        # An unfilled redemption never affected the snapshot; the exchange sale does.
        since = order.trade_date
    if changed:
        notify_ledger_change(order.user_id, since)
    return since


def delete_order(order: Transaction, version: datetime | None) -> date | None:
    """Only a pending purchase had cash in transit. Unfilled sells only reserved shares."""
    check_review(order, version)
    since = order.trade_date if order.type == Transaction.Type.BUY else None
    order.delete()
    notify_ledger_change(order.user_id, since)
    return since
