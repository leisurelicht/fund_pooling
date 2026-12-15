"""每日快照、用户设置与交易日历补充。"""

from django.conf import settings
from django.db import models

from portfolio.models.asset import Asset, AssetPrice


class DailySnapshot(models.Model):
    """用户每日资产定格，全 CNY 口径。

    每日一行。日终前的试算仍需在结算时间按最新流水定稿。
    """

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="snapshots"
    )
    date = models.DateField()
    pending_close = models.BooleanField(default=False, editable=False, verbose_name="等待日终结算")

    total_market_value = models.DecimalField(max_digits=20, decimal_places=2)
    remaining_cost = models.DecimalField(max_digits=20, decimal_places=2)
    holding_gain = models.DecimalField(max_digits=20, decimal_places=2)
    realized_gain = models.DecimalField(max_digits=20, decimal_places=2)

    in_transit = models.DecimalField(max_digits=14, decimal_places=2)
    net_inflow = models.DecimalField(max_digits=14, decimal_places=2)
    daily_gain = models.DecimalField(max_digits=14, decimal_places=2, null=True, blank=True)

    # A 14-digit cent amount over a one-cent base needs 16 integer percent digits.
    daily_gain_pct = models.DecimalField(max_digits=20, decimal_places=4, null=True, blank=True)

    missing_price = models.PositiveIntegerField(default=0)
    missing_fx = models.PositiveIntegerField(default=0)

    daily_gain_reason = models.CharField(max_length=64, blank=True)

    # Dated cash adjustments and opening marks frozen at settlement. Legacy rows
    # populate these on their next explicit settlement.
    valuation_inputs = models.JSONField(null=True, blank=True, editable=False)
    return_inputs = models.JSONField(null=True, blank=True, editable=False)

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


class DependencyScope(models.TextChoices):
    """行情影响本快照估值，或只影响前序基准引起的收益缺口。"""

    VALUATION = "valuation", "当日估值"
    BASELINE = "baseline", "前序估值"


class SnapshotPriceDependency(models.Model):
    """结算时未取得的应有价格，即使当时能沿用旧价也保留。"""

    snapshot = models.ForeignKey(
        DailySnapshot, on_delete=models.CASCADE, related_name="price_dependencies"
    )
    asset = models.ForeignKey(Asset, on_delete=models.PROTECT)
    kind = models.CharField(max_length=8, choices=AssetPrice.Kind.choices)
    date = models.DateField(verbose_name="价格所属日")
    scope = models.CharField(max_length=9, choices=DependencyScope.choices)

    class Meta:
        """按回补行情索引，与同一快照的用途一起去重。"""

        constraints = [
            models.UniqueConstraint(
                fields=["asset", "kind", "date", "snapshot", "scope"],
                name="unique_snapshot_price_dependency",
            )
        ]

    def __str__(self) -> str:
        return f"{self.snapshot_id} {self.asset_id} {self.kind} {self.date} {self.scope}"


class SnapshotFxDependency(models.Model):
    """结算时未取得的估值汇率。"""

    snapshot = models.ForeignKey(
        DailySnapshot, on_delete=models.CASCADE, related_name="fx_dependencies"
    )
    base = models.CharField(max_length=3)
    quote = models.CharField(max_length=3)
    date = models.DateField(verbose_name="汇率日期")
    scope = models.CharField(max_length=9, choices=DependencyScope.choices)

    class Meta:
        """同一快照下以币种对、估值日和用途去重。"""

        constraints = [
            models.UniqueConstraint(
                fields=["base", "quote", "date", "snapshot", "scope"],
                name="unique_snapshot_fx_dependency",
            )
        ]

    def __str__(self) -> str:
        return f"{self.snapshot_id} {self.base}/{self.quote} {self.date} {self.scope}"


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
