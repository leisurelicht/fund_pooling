"""资产字典：基金与股票的基础信息，不带用户外键。

同一只基金在整个系统里只有一条 Asset 记录，不按用户隔离。
"""

from decimal import Decimal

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
    confirm_date = models.DateField(null=True, blank=True)

    amount = models.DecimalField(max_digits=18, decimal_places=2)
    fx_rate = models.DecimalField(max_digits=18, decimal_places=6, default=Decimal("1.0"))

    shares = models.DecimalField(max_digits=18, decimal_places=4)
    nav = models.DecimalField(max_digits=12, decimal_places=4, null=True, blank=True)
    fee = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal("0.00"))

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

    def __str__(self) -> str:
        return f"{self.user.username} {self.type} {self.asset.code} {self.trade_date}"
