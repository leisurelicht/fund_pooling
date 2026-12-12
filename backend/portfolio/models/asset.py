"""资产字典：基金与股票的基础信息，不带用户外键。

同一只基金在整个系统里只有一条 Asset 记录，不按用户隔离。
"""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, time

from django.db import models


@dataclass(frozen=True)
class ProductRules:
    """按指定历史日期解析的规则。未公告的截止时刻和披露时差保持未知。"""

    cutoff_time: time | None
    confirmation_days: int
    open_calendar: str
    nav_calendar: str
    nav_lag_days: int | None
    close_calendar: str
    close_lag_days: int | None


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

    def rules_on(self, day: date, versions: Sequence["AssetRule"] | None = None) -> ProductRules:
        """历史日期仅使用当时已生效的公告。批量读取时可传入按生效日倒序的版本。"""
        rule = (
            AssetRule.objects.filter(asset=self, effective_from__lte=day).first()
            if versions is None
            else next((v for v in versions if v.effective_from <= day), None)
        )
        default_days = 2 if self.type == self.Type.QDII else 1
        return ProductRules(
            cutoff_time=rule.cutoff_time if rule else None,
            confirmation_days=(
                rule.confirmation_days
                if rule and rule.confirmation_days is not None
                else default_days
            ),
            open_calendar=(rule.open_calendar if rule else "") or self.market,
            nav_calendar=(rule.nav_calendar if rule else "") or self.market,
            nav_lag_days=rule.nav_lag_days if rule else None,
            close_calendar=(rule.close_calendar if rule else "") or self.market,
            close_lag_days=rule.close_lag_days if rule else None,
        )


class AssetRule(models.Model):
    """产品公告的一版完整规则，变更以新的生效日期追加。"""

    class Calendar(models.TextChoices):
        """目前交易日历支持的开放市场组合。"""

        CN = "CN", "中国"
        US = "US", "美国"
        CN_US = "CN_US", "中国与美国共同开放"

    asset = models.ForeignKey(Asset, on_delete=models.CASCADE, related_name="rules")
    effective_from = models.DateField(verbose_name="生效日期")
    announcement = models.TextField(verbose_name="公告依据")
    cutoff_time = models.TimeField(null=True, blank=True, verbose_name="申购截止时间（北京时间）")
    confirmation_days = models.PositiveSmallIntegerField(
        null=True, blank=True, verbose_name="确认周期（开放日）"
    )
    open_calendar = models.CharField(
        max_length=5, choices=Calendar.choices, blank=True, verbose_name="申购开放日历"
    )
    nav_calendar = models.CharField(
        max_length=5, choices=Calendar.choices, blank=True, verbose_name="净值披露日历"
    )
    nav_lag_days = models.PositiveSmallIntegerField(
        null=True, blank=True, verbose_name="净值披露时差（披露日历开放日）"
    )
    close_calendar = models.CharField(
        max_length=5, choices=Calendar.choices, blank=True, verbose_name="收盘价披露日历"
    )
    close_lag_days = models.PositiveSmallIntegerField(
        null=True, blank=True, verbose_name="收盘价披露时差（披露日历开放日）"
    )

    class Meta:
        """同日生效的公告合并为一版。"""

        ordering = ["-effective_from"]
        verbose_name = "产品规则"
        verbose_name_plural = verbose_name
        constraints = [
            models.UniqueConstraint(fields=["asset", "effective_from"], name="unique_asset_rule"),
            models.CheckConstraint(condition=~models.Q(announcement=""), name="rule_has_source"),
        ]

    def __str__(self) -> str:
        return f"{self.asset.code} {self.effective_from}"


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

    provider = models.CharField(max_length=32, blank=True, verbose_name="行情提供方")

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
