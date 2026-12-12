"""Create one manual transaction or backfill a platform SIP deduction."""

from datetime import date
from decimal import ROUND_HALF_UP, Decimal, localcontext
from typing import Any, cast

from django.contrib.auth.models import User
from django.db import transaction
from django.utils import timezone
from drf_spectacular.utils import extend_schema, extend_schema_field
from rest_framework import permissions, serializers
from rest_framework.exceptions import ValidationError
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.views import APIView

from portfolio.corporate_actions import ACTION_TYPES, HoldingDateSerializer
from portfolio.domain.applications import effective_date_from_submission
from portfolio.domain.ledger import CENT, ZERO, load_ledger
from portfolio.domain.ledger_writes import LedgerConflict, lock_book, validate_share_history
from portfolio.models import Asset, Channel, DailySnapshot, FxRate, SIPPlan, Transaction
from portfolio.serializers import (
    MAX_RECALCULATION_DAYS,
    SnapshotRangeSerializer,
    TransactionRowSerializer,
)

UNIT = Decimal("0.0001")
PRICE = Decimal("0.0001")
CREATE_TYPES = (
    *ACTION_TYPES,
    Transaction.Type.OPENING_BALANCE,
    Transaction.Type.BUY,
    Transaction.Type.SELL,
)


def exchange_fill(data: dict[str, Any]) -> None:
    """Convert execution units and price to gross proceeds or an inclusive buy payment."""
    amount, shares, nav = data.get("amount"), data.get("shares"), data.get("nav")
    if nav is None or (amount is None and shares is None):
        raise ValidationError("场内成交须填写成交价，以及成交金额或份额")
    fee_in_payment = data["fee"] if data["type"] == Transaction.Type.BUY else ZERO
    with localcontext() as context:
        context.prec = 50
        if shares is not None:
            calculated = (shares * nav + fee_in_payment).quantize(CENT, ROUND_HALF_UP)
            if amount is None:
                amount = calculated
            elif (
                amount != calculated
                and ((amount - fee_in_payment) / nav).quantize(UNIT, ROUND_HALF_UP) != shares
            ):
                raise ValidationError("成交金额、份额、成交价与费用不一致")
        else:
            assert amount is not None
            shares = ((amount - fee_in_payment) / nav).quantize(UNIT, ROUND_HALF_UP)
        # Derived values must fit the stored fields after rounding, just like supplied ones.
        data["amount"] = serializers.DecimalField(18, 2, min_value=CENT).run_validation(amount)
        data["shares"] = serializers.DecimalField(18, 4, min_value=UNIT).run_validation(shares)
    if data["type"] == Transaction.Type.SELL:
        data["net_proceeds"] = data["amount"] - data["fee"]
        if data["net_proceeds"] < 0:
            raise ValidationError({"fee": "手续费不能超过成交毛额"})


def validate_action(data: dict[str, Any]) -> None:
    """Apply the zero-cash, zero-units and positive reinvestment rules."""
    kind = data["type"]
    shares, amount, nav = data.get("shares"), data.get("amount"), data.get("nav")
    if kind != Transaction.Type.REINVEST_DIVIDEND and nav is not None:
        raise ValidationError({"nav": "此类型无需净值"})
    if kind == Transaction.Type.SHARE_ADJUSTMENT:
        if not shares or amount not in (None, ZERO):
            raise ValidationError("无现金拆合须填非零份额增量，金额为零")
        data["amount"] = ZERO
    elif not amount:
        raise ValidationError({"amount": "请填写正的分红金额"})
    elif kind == Transaction.Type.CASH_DIVIDEND:
        if shares not in (None, ZERO):
            raise ValidationError({"shares": "现金分红份额须为零"})
        data["shares"] = ZERO
    elif not shares or shares < 0 or nav is None:
        raise ValidationError("红利再投须填写正的再投份额与净值")


def validate_fill(data: dict[str, Any], otc: bool) -> None:
    """Validate an opening position, an OTC application or an exchange execution."""
    kind = data["type"]
    amount, shares = data.get("amount"), data.get("shares")
    if shares is not None and shares <= 0:
        raise ValidationError({"shares": "份额须大于零"})
    if kind == Transaction.Type.OPENING_BALANCE:
        if amount is None or shares is None or data.get("nav") is not None:
            raise ValidationError("初始持仓须填累计成本与份额，无需净值")
        return
    if not otc:
        exchange_fill(data)
    elif kind == Transaction.Type.SELL and shares is None:
        raise ValidationError({"shares": "场外赎回须填写正的申请份额"})
    if kind == Transaction.Type.BUY and (data.get("amount") or ZERO) <= data["fee"]:
        raise ValidationError({"amount": "实付金额必须大于其中的手续费"})


def validate_fx(asset: Asset, attrs: dict[str, Any]) -> None:
    """Require a positive foreign rate and fix domestic amounts at parity."""
    if asset.currency == Asset.Currency.CNY:
        if attrs.get("fx_rate") not in (None, Decimal(1)):
            raise ValidationError({"fx_rate": "人民币成交汇率须为 1"})
        attrs["fx_rate"] = Decimal(1)
    elif (attrs.get("fx_rate") or ZERO) <= 0:
        raise ValidationError({"fx_rate": "请填写成交汇率，汇率须大于零"})


class EntryIdentity(serializers.Serializer[Any]):
    """Fields sufficient to replay an authenticated owner's earlier successful request."""

    type = serializers.ChoiceField(choices=CREATE_TYPES)
    client_request_id = serializers.UUIDField(required=False, allow_null=True)


class EntrySerializer(HoldingDateSerializer, EntryIdentity):
    """Writable platform facts; ownership, conflicts and balances are checked under lock."""

    trade_date = serializers.DateField()
    asset_code = serializers.SlugRelatedField(slug_field="code", queryset=Asset.objects.all())
    channel_id = serializers.IntegerField(min_value=1)
    venue = serializers.ChoiceField(choices=Transaction.Venue.choices)
    amount = serializers.DecimalField(18, 2, required=False, allow_null=True, min_value=ZERO)
    shares = serializers.DecimalField(18, 4, required=False, allow_null=True)
    nav = serializers.DecimalField(12, 4, required=False, allow_null=True, min_value=PRICE)
    fee = serializers.DecimalField(12, 2, required=False, allow_null=True, min_value=ZERO)
    fx_rate = serializers.DecimalField(18, 6, required=False, allow_null=True)
    realized_gain = serializers.DecimalField(18, 2, required=False, allow_null=True)
    sip_plan_id = serializers.IntegerField(required=False, allow_null=True, min_value=1)
    effective_application_date = serializers.DateField(required=False, allow_null=True)
    submitted_at = serializers.DateTimeField(required=False, allow_null=True)
    notes = serializers.CharField(default="", allow_blank=True, allow_null=True)

    def validate_notes(self, value: str | None) -> str:
        """Store an omitted, blank or null optional note as the model’s empty text."""
        return value or ""

    def validate(self, attrs: dict[str, Any]) -> dict[str, Any]:
        """Validate the chosen kind and derive fields before attempting to write."""
        unknown = self.initial_data.keys() - self.fields.keys()
        if unknown:
            raise ValidationError({key: "创建交易不接受此字段" for key in unknown})
        asset, kind = attrs["asset_code"], attrs["type"]
        otc = attrs["venue"] == Transaction.Venue.OTC
        if not otc and not asset.is_listed and kind not in ACTION_TYPES:
            raise ValidationError({"venue": "该资产没有场内交易场所"})
        validate_fx(asset, attrs)
        if kind not in (Transaction.Type.BUY, Transaction.Type.SELL) and attrs.get("fee"):
            raise ValidationError({"fee": "此类持仓操作不收取交易手续费"})
        if "realized_gain" in attrs and kind != Transaction.Type.OPENING_BALANCE:
            raise ValidationError({"realized_gain": "仅初始持仓可填历史已实现收益"})
        if attrs.get("sip_plan_id") and not (otc and kind == Transaction.Type.BUY):
            raise ValidationError({"sip_plan_id": "仅场外买入可关联定投计划"})
        if attrs.get("fee") is None and not (otc and kind == Transaction.Type.SELL):
            attrs["fee"] = ZERO
        pending = otc and kind in (Transaction.Type.BUY, Transaction.Type.SELL)
        attrs["status"] = Transaction.Status.PENDING if pending else Transaction.Status.CONFIRMED
        submitted = attrs.pop("submitted_at", None)
        if not pending and (attrs.get("effective_application_date") or submitted):
            raise ValidationError("仅场外申请可填有效申请日或提交时间")
        if submitted and submitted > timezone.now():
            raise ValidationError({"submitted_at": "实际提交时间不能晚于当前时间"})
        if submitted and not attrs.get("effective_application_date"):
            attrs["effective_application_date"] = effective_date_from_submission(asset, submitted)
        if kind in ACTION_TYPES:
            validate_action(attrs)
        else:
            validate_fill(attrs, otc)
        return attrs


def check_deduction(plan: SIPPlan, day: date) -> None:
    """Deduplicate all platform outcomes before reserving one more installment."""
    existing = (
        plan.transactions.select_for_update()
        .filter(trade_date=day, user_id=plan.user_id)
        .order_by("pk")
        .first()
    )
    if existing:
        change = existing.status_changes.order_by("-occurred_at", "-pk").first()
        recoverable = (
            existing.type == Transaction.Type.BUY
            and existing.source == Transaction.Source.SIP
            and existing.status == Transaction.Status.VOIDED
            and change is not None
            and change.previous_status == Transaction.Status.PENDING
            and change.new_status == Transaction.Status.VOIDED
        )
        action = "请在原笔选择「恢复为待确认」" if recoverable else "请查看已有流水"
        raise LedgerConflict(
            {
                "detail": f"该计划当日已有流水 #{existing.pk}，{action}",
                "transaction_id": str(existing.pk),
                "action": "restore" if recoverable else "view",
            }
        )
    if day < plan.start_date:
        raise ValidationError({"trade_date": "实扣日早于计划开始日"})
    if plan.end_type == SIPPlan.EndType.BY_DATE and plan.end_date and day > plan.end_date:
        raise ValidationError({"trade_date": "实扣日晚于计划截止日"})
    if plan.end_type == SIPPlan.EndType.BY_COUNT and plan.end_count is not None:
        occupied = plan.transactions.filter(
            user_id=plan.user_id, type="buy", source="sip", status__in=["pending", "confirmed"]
        ).count()
        if occupied >= plan.end_count:
            raise LedgerConflict("该计划的已确认及待确认期数已占满名额，请核对已有流水")


def lock_plan(user: User, asset: Asset, data: dict[str, Any]) -> SIPPlan | None:
    """Acquire the plan after its owner and before reading or locking any deductions."""
    if not (plan_id := data.pop("sip_plan_id", None)):
        return None
    plan = (
        SIPPlan.objects.select_for_update()
        .filter(pk=plan_id, user=user, asset=asset, channel_id=data["channel_id"])
        .first()
    )
    if plan is None:
        raise ValidationError({"sip_plan_id": "请选择本账本中与资产、渠道相符的计划"})
    return plan


class EntryResultSerializer(TransactionRowSerializer):
    """A posted entry with optional batches for the user's explicit snapshot rebuild."""

    recalculate_ranges = serializers.SerializerMethodField()

    class Meta(TransactionRowSerializer.Meta):
        """Include the suggested intervals in both created and idempotent responses."""

        fields = [*TransactionRowSerializer.Meta.fields, "recalculate_ranges"]

    @extend_schema_field(SnapshotRangeSerializer(many=True))
    def get_recalculate_ranges(self, order: Transaction) -> list[dict[str, date]]:
        """Every suggested batch starts and ends on an existing affected snapshot."""
        days = (
            DailySnapshot.objects.filter(user_id=order.user_id, date__gte=order.trade_date)
            .order_by("date")
            .values_list("date", flat=True)
        )
        ranges: list[dict[str, date]] = []
        for day in days.iterator():
            if ranges and (day - ranges[-1]["from_date"]).days < MAX_RECALCULATION_DAYS:
                ranges[-1]["to_date"] = day
            else:
                ranges.append({"from_date": day, "to_date": day})
        return ranges


class TransactionCreateView(APIView):
    """POST a transaction after serializing mutations to its owner's book."""

    permission_classes = [permissions.IsAuthenticated]

    @extend_schema(
        request=EntrySerializer,
        responses={200: EntryResultSerializer, 201: EntryResultSerializer},
    )
    @transaction.atomic
    def post(self, request: Request) -> Response:
        """Reserve units, check all later balances and persist the entry as a single write."""
        identity = EntryIdentity(data=request.data)
        identity.is_valid(raise_exception=True)
        user = lock_book(cast(User, request.user).pk)
        rows = Transaction.objects.filter(user=user)
        if key := identity.validated_data.get("client_request_id"):
            prior = rows.filter(client_request_id=key, type=identity.validated_data["type"]).first()
            if prior:
                return Response(EntryResultSerializer(prior).data)
        form = EntrySerializer(data=request.data)
        form.is_valid(raise_exception=True)
        data = dict(form.validated_data)
        asset = data.pop("asset_code")
        plan = lock_plan(user, asset, data)
        channel = Channel.objects.filter(user=user, pk=data.pop("channel_id")).first()
        if channel is None or (
            channel.is_archived and plan is None and data["type"] not in ACTION_TYPES
        ):
            raise ValidationError(
                {"channel_id": "请选择本账本可用的渠道，归档渠道仅用于历史持仓操作或定投补记"}
            )
        if plan:
            check_deduction(plan, data["trade_date"])
            data.update(sip_plan=plan, source=Transaction.Source.SIP)
        if (
            data["type"] == Transaction.Type.OPENING_BALANCE
            and rows.filter(type=data["type"], asset=asset, channel=channel, venue=data["venue"])
            .exclude(status=Transaction.Status.VOIDED)
            .exists()
        ):
            raise LedgerConflict("该持仓已有初始持仓，请查看已有流水")
        order = rows.create(user=user, asset=asset, channel=channel, **data)
        if data["type"] in (*ACTION_TYPES, Transaction.Type.SELL):
            validate_share_history(load_ledger(user, date.max, asset=asset), order)
        return Response(EntryResultSerializer(order).data, status=201)


class RateQuery(HoldingDateSerializer):
    """Currency and date for a historical entry, including its first-ever position."""

    currency = serializers.ChoiceField(choices=Asset.Currency.choices)


class RateSuggestion(serializers.Serializer[Any]):
    """Optional dated CNY conversion rate."""

    fx_rate = serializers.DecimalField(18, 6, allow_null=True)


class EntryRateView(APIView):
    """Look up a rate even when a first holding has no position valuation yet."""

    permission_classes = [permissions.IsAuthenticated]

    @extend_schema(parameters=[RateQuery], responses=RateSuggestion)
    def get(self, request: Request) -> Response:
        """Use the most recent asset-currency to CNY rate through the chosen date."""
        form = RateQuery(data=request.query_params)
        form.is_valid(raise_exception=True)
        data = form.validated_data
        rate = (
            Decimal(1)
            if data["currency"] == Asset.Currency.CNY
            else FxRate.objects.filter(
                base=data["currency"], quote=Asset.Currency.CNY, date__lte=data["trade_date"]
            )
            .order_by("-date")
            .values_list("rate", flat=True)
            .first()
        )
        return Response(RateSuggestion({"fx_rate": rate}).data)
