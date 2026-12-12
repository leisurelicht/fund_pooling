"""Register an OTC platform outcome under the ledger, plan and application locks."""

import hashlib
import json
from datetime import date
from decimal import ROUND_HALF_UP, Decimal, localcontext
from typing import Any, cast
from uuid import uuid4

from django.contrib.auth.models import User
from django.db import transaction
from django.db.models import Prefetch
from django.shortcuts import get_object_or_404
from django.utils import timezone
from drf_spectacular.utils import extend_schema, extend_schema_field
from rest_framework import permissions, serializers
from rest_framework.exceptions import MethodNotAllowed, ValidationError
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.views import APIView

from portfolio.domain.applications import expected_confirm_date, starts_pending
from portfolio.domain.ledger import CENT, ZERO, load_ledger, proceeds
from portfolio.domain.ledger_writes import LedgerConflict, lock_book, validate_share_history
from portfolio.models import RedemptionCancellation, RedemptionReceipt, SIPPlan, Transaction
from portfolio.serializers import SnapshotRangeSerializer
from portfolio.transaction_entry import PRICE, UNIT, recalculate_ranges, validate_fx
from portfolio.transaction_list import TransactionListRowSerializer, subscription_amount

PENDING, CONFIRMED = Transaction.Status.PENDING, Transaction.Status.CONFIRMED
Remainder = RedemptionReceipt.Remainder


class OutcomeSerializer(serializers.Serializer[Any]):
    """Validate precision before interpreting the selected platform outcome."""

    outcome = serializers.ChoiceField(
        choices=["confirmed", "failed", "cancel_remainder"], default="confirmed"
    )
    confirm_date = serializers.DateField(required=False)
    effective_application_date = serializers.DateField(required=False, allow_null=True)
    failed_on = serializers.DateField(required=False)
    cancelled_on = serializers.DateField(required=False)
    confirmed_amount = serializers.DecimalField(18, 2, min_value=CENT, required=False)
    shares = serializers.DecimalField(18, 4, min_value=UNIT, required=False)
    nav = serializers.DecimalField(12, 4, min_value=PRICE, required=False)
    fee = serializers.DecimalField(12, 2, min_value=ZERO, allow_null=True, required=False)
    net_proceeds = serializers.DecimalField(18, 2, min_value=ZERO, required=False)
    fx_rate = serializers.DecimalField(18, 6, min_value=Decimal("0.000001"), required=False)
    remainder_action = serializers.ChoiceField(
        choices=[Remainder.CANCEL, Remainder.DEFER], required=False
    )
    client_request_id = serializers.UUIDField(required=False)
    version = serializers.DateTimeField(required=False)

    def validate(self, attrs: dict[str, Any]) -> dict[str, Any]:
        """A failure or independent cancellation carries no fill, fee or payment fields."""
        kind = self.context["order"].type
        outcome = attrs["outcome"]
        if outcome == "failed":
            allowed = {"outcome", "failed_on"}
        elif outcome == "cancel_remainder":
            allowed = {"outcome", "cancelled_on", "client_request_id", "version"}
        else:
            allowed = {
                "outcome",
                "confirm_date",
                "effective_application_date",
                "shares",
                "nav",
                "fee",
                "version",
            }
            if kind == Transaction.Type.BUY:
                allowed.add("confirmed_amount")
            else:
                allowed.update({"remainder_action", "net_proceeds", "client_request_id", "fx_rate"})
        extra = self.initial_data.keys() - allowed
        if extra:
            raise ValidationError({key: "此结果不接受该字段" for key in extra})
        return attrs


class ReceiptSerializer(serializers.ModelSerializer[RedemptionReceipt]):
    """A single dated redemption fill in its settlement currency."""

    net_proceeds = serializers.SerializerMethodField()

    def get_net_proceeds(self, receipt: RedemptionReceipt) -> str:
        """Read known fees on historical receipts that predate explicit net amounts."""
        return f"{proceeds(receipt):.2f}"

    class Meta:
        """Expose the platform facts and the key identifying the accepted fill."""

        model = RedemptionReceipt
        fields = [
            "id",
            "client_request_id",
            "confirm_date",
            "shares",
            "nav",
            "amount",
            "fee",
            "net_proceeds",
            "fx_rate",
            "remainder",
        ]


class CancellationSerializer(serializers.ModelSerializer[RedemptionCancellation]):
    """A dated release without settlement, fee or cash flow."""

    class Meta:
        """Expose the unique closure of a deferred balance."""

        model = RedemptionCancellation
        fields = ["client_request_id", "cancelled_on", "released_shares"]


class ConfirmationRow(TransactionListRowSerializer):
    """Confirmation detail includes each actual fill and any independent cancellation."""

    version = serializers.DateTimeField(source="updated_at", read_only=True, allow_null=True)
    receipts = ReceiptSerializer(many=True, read_only=True)
    remainder_cancellation = CancellationSerializer(read_only=True, allow_null=True)
    recalculate_ranges = serializers.SerializerMethodField()

    class Meta(TransactionListRowSerializer.Meta):
        """Extend the ledger row with the history shown in the confirmation dialog."""

        fields = [
            *TransactionListRowSerializer.Meta.fields,
            "receipts",
            "remainder_cancellation",
            "recalculate_ranges",
        ]

    @extend_schema_field(SnapshotRangeSerializer(many=True))
    def get_recalculate_ranges(self, order: Transaction) -> list[dict[str, date]]:
        """Offer explicit snapshot rebuilds starting with the registered event."""
        since = self.context.get("since")
        return recalculate_ranges(order.user_id, since) if since else []


def checked_day(data: dict[str, Any], field: str, earliest: date) -> date:
    """Require the dated platform outcome to fall within its permissible history."""
    day: date | None = data.get(field)
    if day is None or not earliest <= day <= timezone.localdate():
        raise ValidationError({field: f"请填写 {earliest} 至今天之间的平台日期"})
    return day


def locked_order(user: User, pk: int) -> tuple[Transaction, SIPPlan | None]:
    """Resolve ownership inside the book lock before taking a plan or transaction lock."""
    lock_book(user.pk)
    rows = Transaction.objects.filter(user=user)
    reference = get_object_or_404(rows.only("sip_plan_id"), pk=pk)
    plan = None
    if reference.sip_plan_id is not None:
        plan = get_object_or_404(
            SIPPlan.objects.select_for_update(), pk=reference.sip_plan_id, user=user
        )
    return rows.select_for_update().get(pk=pk), plan


def check_version(order: Transaction, data: dict[str, Any], *, required: bool) -> None:
    """Fills changing a deferred balance require a key and the version viewed by the user."""
    if required and not (data.get("client_request_id") and data.get("version")):
        raise ValidationError("登记部分成交或后续结果须提供回单幂等键和原申请版本")
    if "version" in data and data["version"] != order.updated_at:
        raise LedgerConflict("原申请已更新，请重新核对最新回单和待办理份额")


def fail_order(order: Transaction, data: dict[str, Any]) -> date:
    """Keep the original payment or reserved units and date a zero-fill outcome."""
    if order.status == Transaction.Status.FAILED:
        if order.failed_on and order.failed_on == data.get("failed_on"):
            return order.failed_on
        raise LedgerConflict("已登记不同的失败日期")
    if order.status != PENDING or order.receipts.exists():
        raise LedgerConflict("已有成交，不能登记整笔失败")
    day = checked_day(data, "failed_on", order.trade_date)
    order.failed_on, order.status = day, Transaction.Status.FAILED
    order.confirm_date, order.nav, order.fee = None, None, ZERO
    if order.type == Transaction.Type.BUY:
        if not order.amount or order.amount <= 0:
            raise ValidationError("只有已实扣的申购可以登记失败")
        order.shares, order.confirmed_amount = None, ZERO
    else:
        order.amount, order.net_proceeds = ZERO, ZERO
    order.save()
    return day


def finish_plan(plan: SIPPlan | None) -> None:
    """Close a count-limited plan once actual completed installments reach its target."""
    if not plan or plan.end_type != SIPPlan.EndType.BY_COUNT or not plan.end_count:
        return
    count = plan.transactions.filter(
        user_id=plan.user_id, type="buy", source="sip", status=CONFIRMED
    ).count()
    if count >= plan.end_count and plan.status != SIPPlan.Status.ENDED:
        plan.status = SIPPlan.Status.ENDED
        plan.save(update_fields=["status", "updated_at"])


def confirm_buy(order: Transaction, data: dict[str, Any], plan: SIPPlan | None) -> date:
    """Accept one inclusive subscription amount, leaving the original debit intact."""
    amount = data.get("confirmed_amount", order.amount)
    fee = data.get("fee", order.fee)
    shares, nav = data.get("shares", order.shares), data.get("nav", order.nav)
    effective = data.get("effective_application_date", order.effective_application_date)
    if order.status == CONFIRMED:
        prior = (
            subscription_amount(order),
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
            raise LedgerConflict("该申购已登记其他成交结果")
        return order.confirm_date
    check_version(order, data, required=False)
    day = checked_day(data, "confirm_date", effective or order.trade_date)
    missing = {
        k: f"请填写{label}"
        for k, val, label in [("shares", shares, "平台实际份额"), ("nav", nav, "成交净值")]
        if not val or val <= 0
    }
    if missing:
        raise ValidationError(missing)
    if amount is None or not order.amount or not ZERO < amount <= order.amount:
        raise ValidationError({"confirmed_amount": "含费确认金额须大于零且不超过实扣金额"})
    if fee is None or not ZERO <= fee < amount:
        raise ValidationError({"fee": "申购费须为非负数且小于含费确认金额"})
    order.confirmed_amount, order.shares, order.nav, order.fee = amount, shares, nav, fee
    order.confirm_date, order.effective_application_date, order.status = day, effective, CONFIRMED
    order.save()
    finish_plan(plan)
    return day


def fingerprint(data: dict[str, Any]) -> str:
    """Keep normalized submitted facts so an omitted field remains distinct on a keyed retry."""
    facts = {k: v for k, v in data.items() if k not in {"client_request_id", "version"}}
    normalized = json.dumps(facts, sort_keys=True, default=str)
    return hashlib.sha256(normalized.encode()).hexdigest()


def matches_historical_receipt(
    order: Transaction, receipt: RedemptionReceipt, data: dict[str, Any]
) -> bool:
    """Recognize a pre-fingerprint receipt from its verifiable platform facts."""
    earlier = list(order.receipts.filter(pk__lt=receipt.pk))
    balance = (order.shares or ZERO) - sum((r.shares for r in earlier), ZERO)
    shares = data.get("shares", balance)
    partial = shares < balance
    defaults = {
        name: Decimal(value) if value is not None else None
        for name, value in receipt.legacy_defaults.items()
    }
    if not earlier and not partial and "fee" not in data and "fee" not in defaults:
        return False
    fee = data.get("fee", None if earlier or partial else defaults.get("fee"))
    nav = data.get("nav", None if earlier else defaults.get("nav"))
    fx = data.get("fx_rate", None if earlier else defaults.get("fx_rate"))
    if fx is None and order.asset.currency == "CNY":
        fx = Decimal(1)
    net = data.get("net_proceeds")
    if net is None and fee is not None:
        net = receipt.amount - fee
    expected_action = None if receipt.remainder == Remainder.COMPLETE else receipt.remainder
    return (
        data["outcome"] == "confirmed"
        and not (earlier and "effective_application_date" in data)
        and data.get("confirm_date") == receipt.confirm_date
        and data.get("effective_application_date", order.effective_application_date)
        == order.effective_application_date
        and (shares, nav, fee, net, fx)
        == (receipt.shares, receipt.nav, receipt.fee, proceeds(receipt), receipt.fx_rate)
        and data.get("remainder_action") == expected_action
    )


def existing_redemption(order: Transaction, data: dict[str, Any]) -> Response | None:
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
            return Response(
                ConfirmationRow(order, context={"since": cancellation.cancelled_on}).data
            )
        raise LedgerConflict("该回单幂等键已用于不同结果")
    receipt = order.receipts.filter(client_request_id=key).first()
    if not receipt:
        return None
    matches = (
        receipt.request_fingerprint == fingerprint(data)
        if receipt.request_fingerprint
        else matches_historical_receipt(order, receipt, data)
    )
    if not matches:
        raise LedgerConflict("该回单幂等键已用于不同结果")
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
    as_posted.nav = receipt.nav if len(fills) == 1 else None
    current_result = (
        not cancellation
        and order.status == as_posted.status
        and not order.receipts.filter(pk__gt=receipt.pk).exists()
    )
    version = receipt.result_version or (order.updated_at if current_result else None)
    if version is not None:
        as_posted.updated_at = version
    result = ConfirmationRow(as_posted, context={"since": receipt.confirm_date}).data
    if version is None:
        # This historical receipt predates version capture. No writable version can be
        # paired with its old balance; the detail endpoint provides the current pair.
        result["version"] = None
    return Response(result)


def summarize_fills(order: Transaction, fills: list[RedemptionReceipt]) -> None:
    """Project receipt totals onto the parent, including older rows with only a gross and fee."""
    money = serializers.DecimalField(18, 2, min_value=ZERO)
    order.amount = money.run_validation(sum((r.amount for r in fills), ZERO))
    order.net_proceeds = money.run_validation(sum((proceeds(r) for r in fills), ZERO))
    fees = [r.fee for r in fills if r.fee is not None]
    order.fee = (
        serializers.DecimalField(12, 2).run_validation(sum(fees, ZERO))
        if len(fees) == len(fills)
        else None
    )


def cancel_balance(
    order: Transaction, data: dict[str, Any], fills: list[RedemptionReceipt], remaining: Decimal
) -> date:
    """Release the unfilled balance as of the cancellation date, keeping each receipt intact."""
    if not fills or fills[-1].remainder != Remainder.DEFER or remaining <= 0:
        raise LedgerConflict("仅有延期余量的赎回可登记取消")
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
    money_field = serializers.DecimalField(18, 2, min_value=ZERO)
    money_field.run_validation(gross)
    if net is None:
        if fee is None:
            raise ValidationError({"net_proceeds": "请填写净赎回款或本次赎回费"})
        net = gross - fee
    if net < 0:
        raise ValidationError({"net_proceeds": "净赎回款不能为负数"})
    return gross, net


def add_fill(
    order: Transaction, data: dict[str, Any], fills: list[RedemptionReceipt], remaining: Decimal
) -> date:
    """Book the platform fill and close or reserve the rest of the original application."""
    shares = data.get("shares", remaining)
    partial = shares < remaining
    check_version(order, data, required=partial or bool(fills))
    if shares <= 0 or shares > remaining:
        raise ValidationError({"shares": "本次成交份额须为正数且不超过待办理份额"})
    action = data.get("remainder_action")
    if bool(action) != partial:
        raise ValidationError({"remainder_action": "仅部分成交须选择余量取消或延期"})
    if fills and "effective_application_date" in data:
        raise ValidationError({"effective_application_date": "仅首次成交可核对有效申请日"})
    effective = data.get("effective_application_date", order.effective_application_date)
    day = checked_day(
        data,
        "confirm_date",
        max(effective or order.trade_date, fills[-1].confirm_date if fills else date.min),
    )
    nav = data.get("nav", None if fills else order.nav)
    if nav is None or nav <= 0:
        raise ValidationError({"nav": "请填写本次成交净值"})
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
    order.nav = nav if not fills else None
    if not fills and not partial:
        order.fx_rate = conversion["fx_rate"]
    order.status = PENDING if action == Remainder.DEFER else CONFIRMED
    order.confirm_date = day if order.status == CONFIRMED else None
    order.save()
    fill.result_version = order.updated_at
    fill.save()
    return day


def legacy_full_retry(
    order: Transaction, data: dict[str, Any], fills: list[RedemptionReceipt]
) -> date:
    """An unkeyed retry can only refer to a single full execution."""
    if (
        data["outcome"] == "confirmed"
        and "client_request_id" not in data
        and not data.get("remainder_action")
        and not (fills and fills[0].remainder != Remainder.COMPLETE)
    ):
        facts = {
            "shares": order.shares,
            "nav": order.nav,
            "fee": order.fee,
            "net_proceeds": proceeds(order),
            "fx_rate": order.fx_rate,
            "effective_application_date": order.effective_application_date,
        }
        if (
            order.confirm_date
            and data.get("confirm_date") == order.confirm_date
            and all(data[k] == v for k, v in facts.items() if k in data)
        ):
            return order.confirm_date
    raise LedgerConflict("原申请已结案，请核对已登记的结果")


def record_outcome(order: Transaction, data: dict[str, Any], plan: SIPPlan | None) -> date:
    """Dispatch a validated result with all locks held."""
    if data["outcome"] == "failed":
        return fail_order(order, data)
    if order.status == Transaction.Status.FAILED:
        raise LedgerConflict("原申请已登记整笔失败")
    if order.type == Transaction.Type.BUY:
        if data["outcome"] == "cancel_remainder":
            raise ValidationError("仅延期赎回可登记余量取消")
        return confirm_buy(order, data, plan)
    fills = list(order.receipts.all())
    if order.status == CONFIRMED:
        return legacy_full_retry(order, data, fills)
    remaining = (order.shares or ZERO) - sum((r.shares for r in fills), ZERO)
    if data["outcome"] == "cancel_remainder":
        return cancel_balance(order, data, fills, remaining)
    return add_fill(order, data, fills, remaining)


class EffectiveDateSerializer(serializers.Serializer[Any]):
    """A platform T being reviewed in the confirmation dialog."""

    effective_application_date = serializers.DateField()


class ExpectedDateSerializer(serializers.Serializer[Any]):
    """The read-only estimated date calculated from the proposed T."""

    expected_confirm_date = serializers.DateField(allow_null=True)


class TransactionConfirmView(APIView):
    """Record the platform outcome, or preview an estimate from a proposed application date."""

    permission_classes = [permissions.IsAuthenticated]

    @extend_schema(parameters=[EffectiveDateSerializer], responses=ExpectedDateSerializer)
    def get(self, request: Request, pk: int) -> Response:
        """Use the same product calendar as the SIP reminder without changing the application."""
        order = get_object_or_404(Transaction, pk=pk, user=request.user, type="buy", venue="otc")
        form = EffectiveDateSerializer(data=request.query_params)
        form.is_valid(raise_exception=True)
        estimate = expected_confirm_date(
            order.asset, form.validated_data["effective_application_date"]
        )
        return Response({"expected_confirm_date": estimate})

    @extend_schema(request=OutcomeSerializer, responses=ConfirmationRow)
    @transaction.atomic
    def post(self, request: Request, pk: int) -> Response:
        """Atomically register, validate the historical book, then suggest affected snapshots."""
        user = cast(User, request.user)
        order, plan = locked_order(user, pk)
        if order.status == Transaction.Status.VOIDED or not starts_pending(order.venue, order.type):
            raise ValidationError("仅可办理未作废的场外申请")
        form = OutcomeSerializer(data=request.data, context={"order": order})
        form.is_valid(raise_exception=True)
        if repeat := existing_redemption(order, form.validated_data):
            return repeat
        previous = order.updated_at
        original_start = order.share_history_start
        since = record_outcome(order, form.validated_data, plan)
        if order.updated_at != previous:
            validate_share_history(
                load_ledger(user, date.max, asset=order.asset),
                order,
                since=min(original_start, order.share_history_start, since),
            )
        order.refresh_from_db()
        return Response(ConfirmationRow(order, context={"since": since}).data)


@transaction.atomic
def guard_filled_application(_view: APIView, request: Request, pk: int) -> Response:
    """Preserve partial fills while voiding and general edit/delete are pending implementation."""
    order, _ = locked_order(cast(User, request.user), pk)
    if order.receipts.exists():
        raise LedgerConflict("已有成交回单，不能整笔作废、修改或删除，请核对平台结果")
    raise MethodNotAllowed(request.method or "POST")


class TransactionReceiptView(APIView):
    """Read the original row, its fills and its deferred balance closure."""

    permission_classes = [permissions.IsAuthenticated]

    @extend_schema(responses=ConfirmationRow)
    def get(self, request: Request, pk: int) -> Response:
        """Show the current user's receipt history."""
        order = get_object_or_404(Transaction, pk=pk, user=request.user)
        return Response(ConfirmationRow(order).data)

    patch = extend_schema(exclude=True)(guard_filled_application)
    delete = extend_schema(exclude=True)(guard_filled_application)


class TransactionVoidGuard(APIView):
    """Reject void attempts against an already filled application."""

    permission_classes = [permissions.IsAuthenticated]
    post = extend_schema(exclude=True)(guard_filled_application)
