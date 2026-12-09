"""资产字典：基金与股票的基础信息，不带用户外键。

同一只基金在整个系统里只有一条 Asset 记录，不按用户隔离。
"""

from decimal import Decimal

from django.conf import settings
from django.db import models
from django.db.models import Q


class Asset(models.Model):
    """基金或股票的基础信息。"""

    code = models.CharField(max_length=8, unique=True)
    name = models.CharField(max_length=128)

    class Type(models.TextChoices):
        """基金与股票的类型。"""

        STOCK = "stock", "股票型"
        MIX = "mix", "混合型"
        BOND = "bond", "债券型"
        INDEX = "index", "指数型"
        QDII = "qdii", "QDII"
        FOF = "fof", "FOF"
        MONEY = "money", "货币型"
        OTHER = "other", "其他"

    type = models.CharField(max_length=16, choices=Type.choices)

    class Currency(models.TextChoices):
        """计价币种。"""

        CNY = "CNY", "人民币"
        USD = "USD", "美元"

    currency = models.CharField(max_length=3, choices=Currency.choices, default=Currency.CNY)

    class Market(models.TextChoices):
        """标的市场，决定用哪套交易日历。"""

        CN = "CN", "中国"
        US = "US", "美国"

    market = models.CharField(max_length=2, choices=Market.choices, default=Market.CN)

    is_listed = models.BooleanField(default=False)

    manager = models.CharField(max_length=64, blank=True)
    risk_level = models.CharField(max_length=16, blank=True)

    class Status(models.TextChoices):
        """资产状态。"""

        NORMAL = "normal", "正常"
        LIQUIDATED = "liquidated", "已清盘"
        SUSPENDED = "suspended", "暂停申购"

    status = models.CharField(max_length=16, choices=Status.choices, default=Status.NORMAL)

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        """资产默认按代码升序排列。"""

        verbose_name = "资产"
        verbose_name_plural = verbose_name
        ordering = ["code"]

    def __str__(self) -> str:
        return f"{self.code} {self.name}"


class AssetPrice(models.Model):
    """每只资产每个自然日的价格快照。

    同一资产同一天最多三条记录，按 kind 区分（净值 / 收盘价 / IOPV）。
    """

    asset = models.ForeignKey(Asset, on_delete=models.PROTECT, related_name="prices")
    date = models.DateField()
    price = models.DecimalField(max_digits=12, decimal_places=4)

    class Kind(models.TextChoices):
        """价格类型。"""

        NAV = "nav", "单位净值"
        CLOSE = "close", "收盘价"
        IOPV = "iopv", "参考净值"

    kind = models.CharField(max_length=8, choices=Kind.choices)

    class Source(models.TextChoices):
        """数据来源。"""

        AUTO = "auto", "自动同步"
        MANUAL = "manual", "手工填写"

    source = models.CharField(max_length=8, choices=Source.choices, default=Source.AUTO)

    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        """每个资产每个自然日的每种价格唯一条目。"""

        verbose_name = "价格"
        verbose_name_plural = verbose_name
        ordering = ["asset", "-date", "kind"]
        constraints = [
            models.UniqueConstraint(
                fields=["asset", "date", "kind"],
                name="unique_asset_price",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.asset.code} {self.date} [{self.kind}]"


class FxRate(models.Model):
    """每日汇率快照。

    只存单向（如 USD/CNY），反向汇率由代码取倒数，避免两份数据不一致。
    """

    date = models.DateField()
    base = models.CharField(max_length=3)
    quote = models.CharField(max_length=3)
    rate = models.DecimalField(max_digits=18, decimal_places=6)

    class Source(models.TextChoices):
        """数据来源。"""

        AUTO = "auto", "自动同步"
        MANUAL = "manual", "手工填写"

    source = models.CharField(max_length=8, choices=Source.choices, default=Source.AUTO)

    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        """每币种对每天只能存一条汇率。"""

        verbose_name = "汇率"
        verbose_name_plural = verbose_name
        ordering = ["-date", "base"]
        constraints = [
            models.UniqueConstraint(
                fields=["base", "quote", "date"],
                name="unique_fx_rate",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.base}/{self.quote} {self.date} = {str(self.rate)}"


class Channel(models.Model):
    """购买渠道（支付宝、天天基金、券商等），属于具体用户。"""

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="channels"
    )
    name = models.CharField(max_length=64)

    class Type(models.TextChoices):
        """渠道类别。"""

        THIRD_PARTY = "third_party", "第三方平台"
        BANK = "bank", "银行"
        BROKER = "broker", "券商"
        DIRECT = "direct", "直销"

    type = models.CharField(max_length=16, choices=Type.choices)

    is_default = models.BooleanField(default=False)
    is_archived = models.BooleanField(default=False)

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        """每个用户至多一个默认渠道。"""

        verbose_name = "渠道"
        verbose_name_plural = verbose_name
        ordering = ["-is_default", "name"]
        constraints = [
            models.UniqueConstraint(
                fields=["user"],
                condition=models.Q(is_default=True),
                name="unique_default_channel_per_user",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.user.username} → {self.name}"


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


class SIPPlan(models.Model):
    """定投计划：意向（不是事实），扣款日自动生成待确认交易。"""

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="sip_plans"
    )
    asset = models.ForeignKey(Asset, on_delete=models.PROTECT, related_name="sip_plans")
    channel = models.ForeignKey(Channel, on_delete=models.PROTECT, related_name="sip_plans")

    amount = models.DecimalField(max_digits=14, decimal_places=2)

    class Frequency(models.TextChoices):
        """扣款周期。"""

        DAILY = "daily", "每日"
        WEEKLY = "weekly", "每周"
        BIWEEKLY = "biweekly", "双周"
        MONTHLY = "monthly", "每月"

    frequency = models.CharField(max_length=16, choices=Frequency.choices)

    deduction_day = models.PositiveSmallIntegerField(
        null=True,
        blank=True,
        help_text="月扣 1–28，周扣 1–7（ISO）；每日定投为空",
    )

    class OnNonTrading(models.TextChoices):
        """非交易日的处理策略。每日定投不使用此策略。"""

        POSTPONE = "postpone", "顺延"
        SKIP = "skip", "跳过"

    on_non_trading = models.CharField(
        max_length=12,
        choices=OnNonTrading.choices,
        default=OnNonTrading.POSTPONE,
    )

    start_date = models.DateField()

    class EndType(models.TextChoices):
        """结束条件。"""

        UNLIMITED = "unlimited", "不限"
        BY_COUNT = "by_count", "按期数"
        BY_DATE = "by_date", "按截止日"

    end_type = models.CharField(max_length=12, choices=EndType.choices, default=EndType.UNLIMITED)
    end_count = models.PositiveIntegerField(null=True, blank=True)
    end_date = models.DateField(null=True, blank=True)

    class Status(models.TextChoices):
        """计划状态。"""

        ACTIVE = "active", "进行中"
        PAUSED = "paused", "已暂停"
        ENDED = "ended", "已结束"

    status = models.CharField(max_length=12, choices=Status.choices, default=Status.ACTIVE)

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        """按用户和状态索引。"""

        verbose_name = "定投计划"
        verbose_name_plural = verbose_name
        ordering = ["-created_at"]
        indexes = [
            models.Index(fields=["user", "status"]),
        ]

    def __str__(self) -> str:
        return f"{self.user.username} {self.asset.code} {self.frequency}"


class DailySnapshot(models.Model):
    """用户每日资产定格，全 CNY 口径。

    每天结算时写入一行；已有日期的快照不自动改写。
    """

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="snapshots"
    )
    date = models.DateField()

    total_market_value = models.DecimalField(max_digits=20, decimal_places=2)
    remaining_cost = models.DecimalField(max_digits=20, decimal_places=2)
    holding_gain = models.DecimalField(max_digits=20, decimal_places=2)
    realized_gain = models.DecimalField(max_digits=20, decimal_places=2)

    in_transit = models.DecimalField(max_digits=14, decimal_places=2)
    net_inflow = models.DecimalField(max_digits=14, decimal_places=2)
    daily_gain = models.DecimalField(max_digits=14, decimal_places=2, null=True, blank=True)

    daily_gain_pct = models.DecimalField(max_digits=8, decimal_places=4, null=True, blank=True)

    missing_price = models.PositiveIntegerField(default=0)
    missing_fx = models.PositiveIntegerField(default=0)

    daily_gain_reason = models.CharField(max_length=64, blank=True)

    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        """每个用户每天只能有一条快照。"""

        verbose_name = "每日快照"
        verbose_name_plural = verbose_name
        ordering = ["-date"]
        constraints = [
            models.UniqueConstraint(
                fields=["user", "date"],
                name="unique_snapshot_per_user_date",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.user.username} {self.date}"


class UserSettings(models.Model):
    """用户级开关与同步状态。"""

    user = models.OneToOneField(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="settings"
    )

    price_sync_enabled = models.BooleanField(default=True)
    fx_sync_enabled = models.BooleanField(default=True)

    price_synced_at = models.DateTimeField(null=True, blank=True)
    fx_synced_at = models.DateTimeField(null=True, blank=True)

    last_sync_failures = models.JSONField(null=True, blank=True)

    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        """每位用户仅有一份设置。"""

        verbose_name = "用户设置"
        verbose_name_plural = verbose_name

    def __str__(self) -> str:
        return f"{self.user.username} 设置"


class TradingHoliday(models.Model):
    """交易日历的补充数据：工作日但休市的日子。"""

    date = models.DateField(unique=True)
    name = models.CharField(max_length=32)

    class Meta:
        """按日期唯一排列。"""

        verbose_name = "节假日"
        verbose_name_plural = verbose_name
        ordering = ["date"]

    def __str__(self) -> str:
        return f"{self.date} {self.name}"
