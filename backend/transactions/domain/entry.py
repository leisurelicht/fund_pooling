"""Platform rules and derived amounts shared by manual entries and corrections."""

from decimal import ROUND_HALF_UP, Decimal, localcontext
from typing import Any

from django.utils import timezone

from core.errors import InvalidInputError
from market_data.models import Asset
from transactions.domain.amounts import UNIT, checked_decimal
from transactions.domain.applications import effective_date_from_submission, starts_pending
from transactions.domain.ledger import CENT, ZERO
from transactions.models import Transaction

ACTION_TYPES = (
    Transaction.Type.CASH_DIVIDEND,
    Transaction.Type.REINVEST_DIVIDEND,
    Transaction.Type.SHARE_ADJUSTMENT,
)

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
        raise InvalidInputError("场内成交须填写成交价，以及成交金额或份额")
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
                raise InvalidInputError("成交金额、份额、成交价与费用不一致")
        else:
            assert amount is not None
            shares = ((amount - fee_in_payment) / nav).quantize(UNIT, ROUND_HALF_UP)
        # Derived values must fit the stored fields after rounding, just like supplied ones.
        data["amount"] = checked_decimal(amount, minimum=CENT)
        data["shares"] = checked_decimal(shares, places=4, minimum=UNIT)
    if data["type"] == Transaction.Type.SELL:
        data["net_proceeds"] = data["amount"] - data["fee"]
        if data["net_proceeds"] < 0:
            raise InvalidInputError({"fee": "手续费不能超过成交毛额"})


def validate_action(data: dict[str, Any]) -> None:
    """Apply the zero-cash, zero-units and positive reinvestment rules."""
    kind = data["type"]
    shares, amount, nav = data.get("shares"), data.get("amount"), data.get("nav")
    if kind != Transaction.Type.REINVEST_DIVIDEND and nav is not None:
        raise InvalidInputError({"nav": "此类型无需净值"})
    if kind == Transaction.Type.SHARE_ADJUSTMENT:
        if not shares or amount not in (None, ZERO):
            raise InvalidInputError("无现金拆合须填非零份额增量，金额为零")
        data["amount"] = ZERO
    elif not amount:
        raise InvalidInputError({"amount": "请填写正的分红金额"})
    elif kind == Transaction.Type.CASH_DIVIDEND:
        if shares not in (None, ZERO):
            raise InvalidInputError({"shares": "现金分红份额须为零"})
        data["shares"] = ZERO
    elif not shares or shares < 0 or nav is None:
        raise InvalidInputError("红利再投须填写正的再投份额与净值")


def validate_fill(data: dict[str, Any], otc: bool) -> None:
    """Validate an opening position, an OTC application or an exchange execution."""
    kind = data["type"]
    amount, shares = data.get("amount"), data.get("shares")
    if shares is not None and shares <= 0:
        raise InvalidInputError({"shares": "份额须大于零"})
    if kind == Transaction.Type.OPENING_BALANCE:
        if amount is None or shares is None or data.get("nav") is not None:
            raise InvalidInputError("初始持仓须填累计成本与份额，无需净值")
        return
    if not otc:
        exchange_fill(data)
    elif kind == Transaction.Type.SELL and shares is None:
        raise InvalidInputError({"shares": "场外赎回须填写正的申请份额"})
    if kind == Transaction.Type.BUY and (data.get("amount") or ZERO) <= data["fee"]:
        raise InvalidInputError({"amount": "实付金额必须大于其中的手续费"})


def validate_fx(asset: Asset, attrs: dict[str, Any]) -> None:
    """Require a positive foreign rate and fix domestic amounts at parity."""
    if asset.currency == Asset.Currency.CNY:
        if attrs.get("fx_rate") not in (None, Decimal(1)):
            raise InvalidInputError({"fx_rate": "人民币成交汇率须为 1"})
        attrs["fx_rate"] = Decimal(1)
    elif (attrs.get("fx_rate") or ZERO) <= 0:
        raise InvalidInputError({"fx_rate": "请填写成交汇率，汇率须大于零"})


def validate_entry(attrs: dict[str, Any]) -> dict[str, Any]:
    """Apply the same venue, fee, currency and settlement rules on entry and correction."""
    asset, kind = attrs["asset_code"], attrs["type"]
    otc = attrs["venue"] == Transaction.Venue.OTC
    if not otc and not asset.is_listed and kind not in ACTION_TYPES:
        raise InvalidInputError({"venue": "该资产没有场内交易场所"})
    validate_fx(asset, attrs)
    if kind not in (Transaction.Type.BUY, Transaction.Type.SELL) and attrs.get("fee"):
        raise InvalidInputError({"fee": "此类持仓操作不收取交易手续费"})
    if "realized_gain" in attrs and kind != Transaction.Type.OPENING_BALANCE:
        raise InvalidInputError({"realized_gain": "仅初始持仓可填历史已实现收益"})
    if attrs.get("sip_plan_id") and not (otc and kind == Transaction.Type.BUY):
        raise InvalidInputError({"sip_plan_id": "仅场外买入可关联定投计划"})
    if attrs.get("fee") is None and not (otc and kind == Transaction.Type.SELL):
        attrs["fee"] = ZERO
    pending = starts_pending(attrs["venue"], kind)
    attrs["status"] = Transaction.Status.PENDING if pending else Transaction.Status.CONFIRMED
    submitted = attrs.pop("submitted_at", None)
    if not pending and (attrs.get("effective_application_date") or submitted):
        raise InvalidInputError("仅场外申请可填有效申请日或提交时间")
    if submitted and submitted > timezone.now():
        raise InvalidInputError({"submitted_at": "实际提交时间不能晚于当前时间"})
    if submitted and not attrs.get("effective_application_date"):
        attrs["effective_application_date"] = effective_date_from_submission(asset, submitted)
    if kind in ACTION_TYPES:
        validate_action(attrs)
    else:
        validate_fill(attrs, otc)
    return attrs
