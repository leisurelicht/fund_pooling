"""各资产共享的历史原币行情。"""

from django.db import models

from market_data.models.asset import Asset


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
