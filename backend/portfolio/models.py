"""资产字典：基金与股票的基础信息，不带用户外键。

同一只基金在整个系统里只有一条 Asset 记录，不按用户隔离。
"""

from django.db import models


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
