"""Record a transfer pair and validate the complete history of both holdings."""

from datetime import date
from decimal import Decimal
from typing import Any
from uuid import UUID, uuid4

from django.contrib.auth.models import User

from channels.models import UserChannel
from core.errors import ConflictError, InvalidInputError
from market_data.models import Asset
from market_data.models.fx import rate_on
from transactions.domain.amounts import checked_decimal
from transactions.domain.balances import Balance, replay_balances
from transactions.domain.ledger import CENT, ZERO, Ledger, load_ledger
from transactions.domain.ledger_writes import check_share_events, holding_key, notify_ledger_change
from transactions.models import Transaction

OUT, IN = Transaction.Type.TRANSFER_OUT, Transaction.Type.TRANSFER_IN


def existing_pair(user: User, key: UUID | None) -> list[Transaction]:
    """Return only a complete pair from this ledger for the same transfer request."""
    if not key:
        return []
    pair = list(
        Transaction.objects.filter(user=user, client_request_id=key, type__in=(OUT, IN)).order_by(
            "-type"
        )
    )
    if pair:
        if (
            [row.type for row in pair] != [OUT, IN]
            or not pair[0].transfer_group
            or pair[0].transfer_group != pair[1].transfer_group
        ):
            raise ConflictError("该请求缺少完整的转移配对，请核对原流水")
    return pair


def transfer_values(
    source: Balance, shares: Decimal, fee: Decimal, ledger: Ledger
) -> tuple[Decimal, Decimal]:
    """Round once for the recorded facts; paired replay moves the unrounded pools."""
    original, _ = source.proportional_cost(shares)
    amount = checked_decimal(original.quantize(CENT), minimum=None)
    if source.asset.currency == Asset.Currency.CNY:
        return amount, Decimal(1)
    if source.original_cost:
        rate = source.cost / source.original_cost
    else:
        # There is no weighted cost rate. Only an actual fee needs a currency conversion.
        quote = rate_on(source.asset.currency, ledger.day)
        if fee and (quote is None or quote <= ZERO):
            raise InvalidInputError(
                {"fee": "零成本持仓缺少转移日可用汇率，请先同步该日汇率再登记转托管费"}
            )
        # A fee-free zero-cost move has no monetary FX effect. When there is no quote,
        # retain the recorded rate from the source's most recent unit acquisition.
        assert source.channel is not None
        rate = (
            quote
            if quote is not None and quote > ZERO
            else next(
                event.fx
                for event in reversed(ledger.settlements)
                if event.order.channel_id == source.channel.pk
                and event.order.venue == source.venue
                and event.share_change > 0
            )
        )
    return amount, rate.quantize(Decimal("0.000001"))


def write_pair(user: User, data: dict[str, Any]) -> list[Transaction]:
    """Read dated availability under the book lock and validate the entire proposed history."""
    asset, day, shares = data["asset_code"], data["trade_date"], data["shares"]
    channels = UserChannel.objects.filter(user=user).in_bulk(
        [data["from_channel_id"], data["to_channel_id"]]
    )
    source = channels.get(data["from_channel_id"])
    target = channels.get(data["to_channel_id"])
    if source is None:
        raise InvalidInputError({"from_channel_id": "请选择本账本的转出渠道"})
    if target is None or target.is_archived:
        raise InvalidInputError({"to_channel_id": "请选择本账本未归档的转入渠道"})
    ledger = load_ledger(user, day, asset=asset)
    dated = replay_balances(ledger)
    balance = dated.get((asset.pk, source.pk, data["from_venue"]))
    available = balance.shares - balance.reserved if balance else ZERO
    if balance is None or shares > available:
        raise InvalidInputError(
            {"detail": f"份额不足，可用 {available} 份", "available_shares": str(available)}
        )
    fee = data["fee"] or ZERO
    amount, fx = transfer_values(balance, shares, fee, ledger)
    common = dict(
        user=user,
        asset=asset,
        trade_date=day,
        amount=amount,
        fx_rate=fx,
        transfer_group=uuid4(),
        client_request_id=data.get("client_request_id"),
        status=Transaction.Status.CONFIRMED,
    )
    out = Transaction.objects.create(
        **common, type=OUT, channel=source, venue=data["from_venue"], shares=-shares, fee=fee
    )
    incoming = Transaction.objects.create(
        **common, type=IN, channel=target, venue=data["to_venue"], shares=shares, fee=ZERO
    )
    check_share_events(
        load_ledger(user, date.max, asset=asset),
        {holding_key(out): day, holding_key(incoming): day},
        entry=(day, out.created_at, out.pk),
    )
    notify_ledger_change(user.pk, day)
    return [out, incoming]
