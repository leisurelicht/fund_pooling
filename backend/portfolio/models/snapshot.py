"""资产字典：基金与股票的基础信息，不带用户外键。

同一只基金在整个系统里只有一条 Asset 记录，不按用户隔离。
"""


from django.conf import settings
from django.db import models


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
