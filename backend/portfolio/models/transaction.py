"""交易流水：持仓与成本收益重放的唯一事实来源。"""

from datetime import date
from decimal import Decimal
from typing import Any

from django.conf import settings
from django.db import models
from django.db.models import Q

from portfolio.models.asset import Asset
from portfolio.models.channel import Channel

# SIPPlan imported below as string reference "portfolio.SIPPlan"


class Transaction(models.Model):
    """一笔买卖、分红或份额调整的事实记录。

    已确认交易重放得出持仓；待确认交易不在持仓中体现。
    """

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="transactions"
    )
    asset = models.ForeignKey(Asset, on_delete=models.PROTECT, related_name="transactions")
    channel = models.ForeignKey(Channel, on_delete=models.PROTECT, related_name="transactions")

    class Type(models.TextChoices):
        """交易类型。"""

        OPENING_BALANCE = "opening_balance", "初始持仓"
        BUY = "buy", "买入"
        SELL = "sell", "卖出"
        CASH_DIVIDEND = "cash_dividend", "现金分红"
        REINVEST_DIVIDEND = "reinvest_dividend", "红利再投"
        SHARE_ADJUSTMENT = "share_adjustment", "份额调整"
        TRANSFER_OUT = "transfer_out", "转出"
        TRANSFER_IN = "transfer_in", "转入"

    type = models.CharField(max_length=24, choices=Type.choices)

    class Venue(models.TextChoices):
        """交易场所。"""

        EXCHANGE = "exchange", "场内"
        OTC = "otc", "场外"

    venue = models.CharField(max_length=16, choices=Venue.choices)

    trade_date = models.DateField()
    effective_application_date = models.DateField(null=True, blank=True)
    confirm_date = models.DateField(null=True, blank=True)

    amount = models.DecimalField(max_digits=18, decimal_places=2, null=True, blank=True)
    confirmed_amount = models.DecimalField(max_digits=18, decimal_places=2, null=True, blank=True)
    net_proceeds = models.DecimalField(max_digits=18, decimal_places=2, null=True, blank=True)
    failed_on = models.DateField(null=True, blank=True)
    fx_rate = models.DecimalField(max_digits=18, decimal_places=6, default=Decimal("1.0"))

    shares = models.DecimalField(max_digits=18, decimal_places=4, null=True, blank=True)
    nav = models.DecimalField(max_digits=12, decimal_places=4, null=True, blank=True)
    fee = models.DecimalField(
        max_digits=12, decimal_places=2, null=True, blank=True, default=Decimal("0.00")
    )

    realized_gain = models.DecimalField(
        max_digits=18,
        decimal_places=2,
        null=True,
        blank=True,
        help_text="仅 opening_balance 使用：录入时的历史已实现收益（CNY）",
    )

    sip_plan = models.ForeignKey(
        "portfolio.SIPPlan",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="transactions",
    )

    transfer_group = models.UUIDField(null=True, blank=True)

    class Status(models.TextChoices):
        """交易状态。"""

        PENDING = "pending", "待确认"
        CONFIRMED = "confirmed", "已确认"
        FAILED = "failed", "整笔失败"
        VOIDED = "voided", "已撤销"

    status = models.CharField(max_length=12, choices=Status.choices, default=Status.PENDING)

    class Source(models.TextChoices):
        """记录来源。"""

        MANUAL = "manual", "手工"
        SIP = "sip", "定投"

    source = models.CharField(max_length=8, choices=Source.choices, default=Source.MANUAL)

    client_request_id = models.UUIDField(null=True, blank=True)
    notes = models.TextField(blank=True)

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        """交易按用户 + 交易日倒序排列。"""

        verbose_name = "交易"
        verbose_name_plural = verbose_name
        ordering = ["-trade_date", "-created_at"]
        indexes = [
            models.Index(fields=["user", "trade_date"]),
            models.Index(fields=["user", "asset", "trade_date"]),
            models.Index(fields=["user", "status"]),
            models.Index(fields=["transfer_group"]),
        ]
        constraints = [
            models.CheckConstraint(
                condition=Q(effective_application_date__isnull=True)
                | Q(venue="otc", type__in=["buy", "sell"]),
                name="effective_date_otc_application",
            ),
            models.CheckConstraint(
                condition=Q(amount__isnull=False)
                | Q(type="sell", venue="otc", status__in=["pending", "voided"]),
                name="amount_required_except_otc_sell",
            ),
            models.CheckConstraint(
                condition=Q(shares__isnull=False)
                | (Q(type="buy", venue="otc") & ~Q(status="confirmed")),
                name="settled_transaction_requires_shares",
            ),
            models.CheckConstraint(
                condition=Q(fee__isnull=False) | Q(type="sell", venue="otc"),
                name="fee_required_except_otc_sell",
            ),
            models.CheckConstraint(
                condition=~Q(status="confirmed", type="sell", fee__isnull=True)
                | Q(net_proceeds__isnull=False),
                name="settled_sell_requires_fee_or_net",
            ),
            models.CheckConstraint(
                condition=Q(confirmed_amount__isnull=True)
                | Q(
                    type="buy",
                    venue="otc",
                    confirmed_amount__gte=0,
                    confirmed_amount__lte=models.F("amount"),
                ),
                name="valid_subscription_amount",
            ),
            models.CheckConstraint(condition=Q(net_proceeds__gte=0), name="net_non_negative"),
            models.CheckConstraint(
                condition=~Q(status="failed")
                | (
                    Q(
                        venue="otc",
                        failed_on__isnull=False,
                        failed_on__gte=models.F("trade_date"),
                        confirm_date__isnull=True,
                    )
                    & (
                        Q(
                            type="buy",
                            amount__gt=0,
                            confirmed_amount__isnull=False,
                            confirmed_amount=0,
                        )
                        | Q(
                            type="sell",
                            shares__gt=0,
                            amount__isnull=False,
                            amount=0,
                            fee__isnull=False,
                            fee=0,
                            confirmed_amount__isnull=True,
                            nav__isnull=True,
                            net_proceeds=0,
                            net_proceeds__isnull=False,
                        )
                    )
                ),
                name="valid_failed_otc_transaction",
            ),
            models.CheckConstraint(condition=models.Q(amount__gte=0), name="amount_non_negative"),
            models.CheckConstraint(condition=models.Q(fee__gte=0), name="fee_non_negative"),
            models.CheckConstraint(
                condition=models.Q(shares__gte=0)
                | models.Q(type__in=["share_adjustment", "transfer_out"]),
                name="shares_non_negative_except_adjustment_out",
            ),
            models.UniqueConstraint(
                fields=["user", "asset", "channel", "venue"],
                condition=models.Q(type="opening_balance", status="confirmed"),
                name="unique_opening_balance_per_user_asset_channel_venue",
            ),
            models.UniqueConstraint(
                fields=["user", "client_request_id", "type"],
                condition=Q(client_request_id__isnull=False),
                name="unique_client_request_per_user_type",
            ),
        ]

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        """Default an unreported OTC redemption fee to unknown on new applications."""
        if (
            not args
            and kwargs.get("type") == self.Type.SELL
            and kwargs.get("venue") == self.Venue.OTC
        ):
            kwargs.setdefault("fee", None)
        super().__init__(*args, **kwargs)

    def __str__(self) -> str:
        return f"{self.user.username} {self.type} {self.asset.code} {self.trade_date}"

    @property
    def share_history_start(self) -> date:
        """First possible holding change for this original row and its platform dates."""
        if self.venue == self.Venue.OTC and self.type == self.Type.BUY and self.confirm_date:
            return min(self.trade_date, self.confirm_date)
        if (
            self.type == self.Type.SELL
            and self.venue == self.Venue.OTC
            and self.effective_application_date
        ):
            return min(self.trade_date, self.effective_application_date)
        return self.trade_date

    def latest_status_change(self) -> "SIPStatusChange | None":
        """Read the newest transition, using the page's prefetched history when present."""
        history = getattr(self, "latest_changes", None)
        if history is not None:
            return next(iter(history), None)
        return self.status_changes.order_by("-occurred_at", "-pk").first()

    def restorable_void_id(self) -> int | None:
        """Identify the latest void only when the original SIP deduction was pending."""
        if (
            self.source != self.Source.SIP
            or self.type != self.Type.BUY
            or self.venue != self.Venue.OTC
            or self.status != self.Status.VOIDED
            or self.sip_plan_id is None
        ):
            return None
        change = self.latest_status_change()
        if (
            change
            and change.previous_status == self.Status.PENDING
            and change.new_status == self.Status.VOIDED
            and not hasattr(change, "reconciliation")
        ):
            return change.pk
        return None


class RedemptionReceipt(models.Model):
    """One settled fill of an OTC redemption application, in the asset currency."""

    class Remainder(models.TextChoices):
        """Platform disposition of the unfilled shares."""

        COMPLETE = "complete", "全部成交"
        CANCEL = "cancel", "余量取消"
        DEFER = "defer", "余量延期"

    transaction = models.ForeignKey(Transaction, on_delete=models.CASCADE, related_name="receipts")
    client_request_id = models.UUIDField()
    legacy_defaults = models.JSONField(default=dict, editable=False)
    request_fingerprint = models.CharField(max_length=64, blank=True, default="")
    result_version = models.DateTimeField(null=True, editable=False)
    confirm_date = models.DateField()
    shares = models.DecimalField(max_digits=18, decimal_places=4)
    nav = models.DecimalField(max_digits=12, decimal_places=4)
    amount = models.DecimalField(max_digits=18, decimal_places=2)
    fee = models.DecimalField(max_digits=12, decimal_places=2, null=True, blank=True)
    net_proceeds = models.DecimalField(max_digits=18, decimal_places=2, null=True, blank=True)
    fx_rate = models.DecimalField(max_digits=18, decimal_places=6)
    remainder = models.CharField(max_length=8, choices=Remainder.choices)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        """Identify retries within the same application and validate settlement values."""

        ordering = ["confirm_date", "created_at", "pk"]
        constraints = [
            models.UniqueConstraint(
                fields=["transaction", "client_request_id"], name="unique_redemption_receipt"
            ),
            models.CheckConstraint(
                condition=Q(
                    shares__gt=0,
                    nav__gt=0,
                    amount__gte=0,
                    fx_rate__gt=0,
                    net_proceeds__gte=0,
                    fee__gte=0,
                )
                & (Q(fee__isnull=False) | Q(net_proceeds__isnull=False)),
                name="valid_receipt_amounts",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.transaction_id} {self.confirm_date} {self.shares}"

    def save(self, **kwargs: Any) -> None:
        """Capture verifiable application defaults for receipts imported without a request."""
        if self._state.adding and not self.request_fingerprint:
            self.legacy_defaults = {
                name: str(value) if (value := getattr(self.transaction, name)) is not None else None
                for name in ("nav", "fee", "fx_rate")
            }
        super().save(**kwargs)


class RedemptionCancellation(models.Model):
    """延期赎回剩余申请单独结案，不形成成交或现金流。"""

    transaction = models.OneToOneField(
        Transaction, on_delete=models.CASCADE, related_name="remainder_cancellation"
    )
    cancelled_on = models.DateField()
    released_shares = models.DecimalField(max_digits=18, decimal_places=4)
    client_request_id = models.UUIDField()
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        """同一申请只结案一次，保存正的实际释放份额。"""

        constraints = [
            models.CheckConstraint(
                condition=Q(released_shares__gt=0), name="positive_redemption_release"
            )
        ]

    def __str__(self) -> str:
        return f"{self.transaction_id} {self.cancelled_on} {self.released_shares}"


class SIPSlotOccupancy(models.Model):
    """A paid slot, a pre-upgrade vacancy, or a slot transferred by an explicit correction."""

    plan = models.ForeignKey("portfolio.SIPPlan", on_delete=models.CASCADE, related_name="slots")
    transaction = models.OneToOneField(
        Transaction, null=True, on_delete=models.CASCADE, related_name="installment_slot"
    )
    slot = models.UUIDField(primary_key=True, editable=False)
    successor = models.UUIDField(null=True, editable=False, db_index=True)

    class Meta:
        """A transferred slot points to another slot and cannot itself hold a debit."""

        constraints = [
            models.CheckConstraint(
                condition=Q(successor__isnull=True)
                | (Q(transaction__isnull=True) & ~Q(successor=models.F("slot"))),
                name="sip_slot_successor_is_distinct_and_unoccupied",
            )
        ]

    def __str__(self) -> str:
        return f"{self.transaction_id} {self.slot}"


class SIPStatusChange(models.Model):
    """A verifiable state transition of an individual SIP deduction."""

    transaction = models.ForeignKey(
        Transaction, on_delete=models.CASCADE, related_name="status_changes"
    )
    quota_slot = models.UUIDField(null=True, editable=False, db_index=True)
    legacy_slot_options = models.JSONField(null=True, editable=False)
    released_capacity = models.BooleanField(default=True, editable=False)
    previous_status = models.CharField(max_length=12, choices=Transaction.Status.choices)
    new_status = models.CharField(max_length=12, choices=Transaction.Status.choices)
    occurred_at = models.DateTimeField(auto_now_add=True)
    replacement = models.ForeignKey(
        Transaction,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="replaced_changes",
    )

    def __str__(self) -> str:
        return f"{self.transaction_id} {self.previous_status} → {self.new_status}"


class SIPReconciliation(models.Model):
    """The user's platform-statement decision for one void operation and its replacement."""

    class Decision(models.TextChoices):
        """Which platform deductions occurred."""

        ORIGINAL = "original", "仅原笔扣款"
        REPLACEMENT = "replacement", "仅补位扣款"
        BOTH = "both", "两笔均扣款"

    change = models.OneToOneField(
        SIPStatusChange, on_delete=models.CASCADE, related_name="reconciliation"
    )
    reviewed_replacement = models.ForeignKey(
        Transaction, null=True, on_delete=models.SET_NULL, related_name="statement_reviews"
    )
    original_slot = models.UUIDField(null=True, editable=False, db_index=True)
    replacement_slot = models.UUIDField(null=True, editable=False, db_index=True)
    decision = models.CharField(max_length=12, choices=Decision.choices)
    client_request_id = models.UUIDField()
    occurred_at = models.DateTimeField(auto_now_add=True)

    # Preserve the reviewed versions and posted row for an exact retry after later activity.
    request_fingerprint = models.CharField(max_length=64, blank=True, default="")
    result = models.JSONField(default=dict, editable=False)

    def __str__(self) -> str:
        return f"{self.change_id} {self.decision}"
