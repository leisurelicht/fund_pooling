"""整理全部持仓行、渠道小计、排序和空账本提示，分页放在接口层。"""

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from django.contrib.auth.models import User

from channels.models import UserChannel
from portfolio.domain.position import PositionRow, PositionTotals, position_totals
from portfolio.services.book import ValuedBook, value_book
from transactions.models import Transaction

ORDERING_FIELDS = {
    "asset_name",
    "shares",
    "market_value",
    "holding_gain",
    "holding_gain_pct",
    "channel_name",
}
DEFAULT_ORDERING = "-market_value"


def _parse_ordering(raw: str | None) -> tuple[str, bool]:
    """解析排序参数，返回 (sort_key, reverse)。"""
    if not raw:
        raw = DEFAULT_ORDERING
    field = raw.removeprefix("-")
    if field not in ORDERING_FIELDS:
        return "market_value", True
    return field, raw.startswith("-")


def _ordered[T](items: list[T], key: Callable[[T], Any], reverse: bool) -> list[T]:
    """Keep unavailable values last in both directions; retain tiebreak order."""
    known = [item for item in items if key(item) is not None]
    return sorted(known, key=key, reverse=reverse) + [item for item in items if key(item) is None]


@dataclass(frozen=True)
class ChannelGroup:
    """渠道按未过滤的全部持仓计算小计，展示时才过滤已清仓的行。"""

    channel_id: int
    channel_name: str
    subtotal: PositionTotals
    rows: list[PositionRow]


@dataclass(frozen=True)
class PositionListing:
    """有渠道分组时按渠道分页，否则按资产行分页。"""

    totals: PositionTotals
    rows: list[PositionRow]
    groups: list[ChannelGroup] | None
    empty_reason: str | None


def _channel_groups(
    rows: list[PositionRow], include_zero: bool, field: str, reverse: bool
) -> list[ChannelGroup]:
    channels: dict[int, list[PositionRow]] = {}
    for row in rows:
        assert row.channel_id is not None
        channels.setdefault(row.channel_id, []).append(row)
    groups = []
    for key, items in channels.items():
        subtotal = position_totals(items)
        if include_zero or subtotal.count:
            visible = items if include_zero else [row for row in items if row.shares > 0]
            groups.append(ChannelGroup(key, items[0].channel_name or "", subtotal, visible))
    groups.sort(key=lambda group: (group.channel_name, group.channel_id))
    if field in {"market_value", "holding_gain", "holding_gain_pct"}:
        return _ordered(groups, lambda group: getattr(group.subtotal, field), reverse)
    if field == "channel_name":
        groups.sort(key=lambda group: group.channel_name, reverse=reverse)
    return groups


def _empty_reason(user: User, book: ValuedBook) -> str:
    if book.rows:
        return "closed_hidden"
    if book.ledger.in_transit:
        return "in_transit"
    if Transaction.objects.filter(user=user).exists():
        return "no_settled_shares"
    if UserChannel.objects.filter(user=user, is_archived=False).exists():
        return "no_transactions"
    return "no_active_channel"


def list_positions(
    user: User, as_of: datetime, *, by_channel: bool, include_zero: bool, ordering: str | None
) -> PositionListing:
    """排序用资产、场所和渠道主键打破并列，防止翻页遗漏。"""
    book = value_book(user, as_of, group="channel" if by_channel else "asset", include_zero=True)
    field, reverse = _parse_ordering(ordering)
    book.rows.sort(key=lambda row: (row.asset_code, row.venue, row.channel_id or 0))
    rows = _ordered(book.rows, lambda row: getattr(row, field), reverse)
    groups = _channel_groups(rows, include_zero, field, reverse) if by_channel else None
    visible = rows if include_zero else [row for row in rows if row.shares > 0]
    return PositionListing(
        book.totals, visible, groups, None if visible else _empty_reason(user, book)
    )
