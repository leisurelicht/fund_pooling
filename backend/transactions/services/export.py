"""Build CSV rows from the same ordered applications and receipts as the ledger list."""

import json
from collections.abc import Iterator
from decimal import Decimal

from django.contrib.auth.models import User
from django.utils import timezone

from market_data.calendar import SHANGHAI
from transactions.models import Transaction
from transactions.queries import transaction_rows

_COLUMNS = (
    "trade_date",
    "asset_code",
    "asset_name",
    "type",
    "venue",
    "channel_name",
    "amount",
    "currency",
    "fx_rate",
    "shares",
    "nav",
    "fee",
    "status",
    "notes",
    "created_at",
    "confirmed_amount",
    "refund_amount",
    "failed_on",
    "net_proceeds",
)


def _text(value: str) -> str:
    # csv.writer 负责分隔符、引号和换行。表格软件还可能把文本当作公式执行。
    return "'" + value if value.lstrip().startswith(("=", "+", "-", "@")) else value


def _fx_rate(tx: Transaction) -> Decimal | str:
    fills = list(tx.receipts.all())
    if not fills:
        return tx.fx_rate
    if all(fill.fx_rate == fills[0].fx_rate for fill in fills):
        return fills[0].fx_rate
    # 同一申请合并为一行。异率回单不能用申请汇率或舍入后的平均值折算，
    # 按成交顺序把每笔汇率和对应的原币净款放入同一 CSV 单元格。
    return json.dumps(
        [
            {
                "confirm_date": fill.confirm_date.isoformat(),
                "amount": str(fill.amount),
                "fee": str(fill.fee) if fill.fee is not None else None,
                "net_proceeds": str(fill.net_proceeds),
                "fx_rate": str(fill.fx_rate),
            }
            for fill in fills
        ],
        separators=(",", ":"),
    )


def _row(tx: Transaction) -> tuple[object, ...]:
    redemption = tx.type == Transaction.Type.SELL and tx.venue == Transaction.Venue.OTC
    return (
        tx.trade_date,
        _text(tx.asset.code),
        _text(tx.asset.name),
        tx.type,
        tx.venue,
        _text(tx.channel.display_name),
        tx.amount,
        _text(tx.asset.currency),
        _fx_rate(tx) if redemption else tx.fx_rate,
        tx.shares,
        tx.nav,
        tx.fee,
        tx.status,
        _text(tx.notes),
        timezone.localtime(tx.created_at, SHANGHAI).isoformat(),
        tx.confirmed_amount,
        tx.refund_amount,
        tx.failed_on,
        tx.net_proceeds if redemption else None,
    )


def export_rows(user: User) -> Iterator[tuple[object, ...]]:
    """Iterate within the caller's book lock to keep receipt batches consistent."""
    yield _COLUMNS
    for order in transaction_rows(user).iterator(chunk_size=500):
        yield _row(order)
