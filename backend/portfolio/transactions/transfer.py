"""Move a holding's units and both cost pools across channels or venues atomically.

持仓转移：将指定份额及其原币/人民币成本池在渠道或场所间成对划转，保证两侧成本结转一致，支持外币连续转移。
"""

from datetime import date
from decimal import Decimal
from typing import Any, cast
from uuid import uuid4

from django.contrib.auth.models import User
from django.db import transaction
from drf_spectacular.utils import extend_schema
from rest_framework import permissions, serializers
from rest_framework.exceptions import ValidationError
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.views import APIView

from accounts.locks import lock_user
from channels.models import UserChannel
from market_data.models import Asset
from market_data.models.fx import rate_on
from portfolio.domain.ledger import CENT, ZERO, Ledger, load_ledger
from portfolio.domain.ledger_writes import LedgerConflict, check_share_events, holding_key
from portfolio.domain.position import Balance, replay_balances
from portfolio.models import Transaction
from portfolio.transactions.corporate_actions import HoldingDateSerializer
from portfolio.transactions.entry import EntryResultSerializer

OUT, IN = Transaction.Type.TRANSFER_OUT, Transaction.Type.TRANSFER_IN


class TransferIdentity(serializers.Serializer[Any]):
    """A retry can retrieve its pair regardless of changes to the source holding."""

    client_request_id = serializers.UUIDField(required=False, allow_null=True)


class TransferInput(HoldingDateSerializer, TransferIdentity):
    """Only the units, date, two endpoints and optional platform fee are writable."""

    trade_date = serializers.DateField()
    asset_code = serializers.SlugRelatedField(slug_field="code", queryset=Asset.objects.all())
    from_channel_id = serializers.IntegerField(min_value=1)
    to_channel_id = serializers.IntegerField(min_value=1)
    from_venue = serializers.ChoiceField(choices=Transaction.Venue.choices)
    to_venue = serializers.ChoiceField(choices=Transaction.Venue.choices)
    shares = serializers.DecimalField(18, 4, min_value=Decimal("0.0001"))
    fee = serializers.DecimalField(12, 2, min_value=ZERO, default=ZERO, allow_null=True)

    def validate(self, attrs: dict[str, Any]) -> dict[str, Any]:
        """Require two distinct rows in the asset and reject caller-supplied cost or FX."""
        if unknown := self.initial_data.keys() - self.fields.keys():
            raise ValidationError({key: "转移不接受此字段" for key in unknown})
        if (attrs["from_channel_id"], attrs["from_venue"]) == (
            attrs["to_channel_id"],
            attrs["to_venue"],
        ):
            raise ValidationError("转出与转入必须是不同的渠道或场所")
        if attrs["to_venue"] == Transaction.Venue.EXCHANGE and not attrs["asset_code"].is_listed:
            raise ValidationError({"to_venue": "该资产没有场内交易场所"})
        return attrs


def transfer_values(
    source: Balance, shares: Decimal, fee: Decimal, ledger: Ledger
) -> tuple[Decimal, Decimal]:
    """Round once for the recorded facts; paired replay moves the unrounded pools."""
    original, _ = source.proportional_cost(shares)
    amount = serializers.DecimalField(18, 2).run_validation(original.quantize(CENT))
    if source.asset.currency == Asset.Currency.CNY:
        return amount, Decimal(1)
    if source.original_cost:
        rate = source.cost / source.original_cost
    else:
        # There is no weighted cost rate. Only an actual fee needs a currency conversion.
        quote = rate_on(source.asset.currency, ledger.day)
        if fee and (quote is None or quote <= ZERO):
            raise ValidationError(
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
        raise ValidationError({"from_channel_id": "请选择本账本的转出渠道"})
    if target is None or target.is_archived:
        raise ValidationError({"to_channel_id": "请选择本账本未归档的转入渠道"})
    ledger = load_ledger(user, day, asset=asset)
    dated = replay_balances(ledger)
    balance = dated.get((asset.pk, source.pk, data["from_venue"]))
    available = balance.shares - balance.reserved if balance else ZERO
    if balance is None or shares > available:
        raise ValidationError(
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
    return [out, incoming]


class TransferCreateView(APIView):
    """Create or replay one pair in outgoing, incoming order."""

    permission_classes = [permissions.IsAuthenticated]

    @extend_schema(
        request=TransferInput,
        responses={200: EntryResultSerializer(many=True), 201: EntryResultSerializer(many=True)},
    )
    @transaction.atomic
    def post(self, request: Request) -> Response:
        """Serialize both legs with every other ledger mutation for this owner."""
        identity = TransferIdentity(data=request.data)
        identity.is_valid(raise_exception=True)
        user = lock_user(cast(User, request.user).pk)
        if key := identity.validated_data.get("client_request_id"):
            pair = list(
                Transaction.objects.filter(
                    user=user, client_request_id=key, type__in=(OUT, IN)
                ).order_by("-type")
            )
            if pair:
                if (
                    [row.type for row in pair] != [OUT, IN]
                    or not pair[0].transfer_group
                    or pair[0].transfer_group != pair[1].transfer_group
                ):
                    raise LedgerConflict("该请求缺少完整的转移配对，请核对原流水")
                return Response(EntryResultSerializer(pair, many=True).data)
        form = TransferInput(data=request.data)
        form.is_valid(raise_exception=True)
        pair = write_pair(user, form.validated_data)
        return Response(EntryResultSerializer(pair, many=True).data, status=201)
