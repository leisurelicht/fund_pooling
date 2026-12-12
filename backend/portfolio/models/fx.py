"""汇率：每币种对每日的汇率快照，只存单向报价。"""

from django.db import models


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

    provider = models.CharField(max_length=32, blank=True, verbose_name="行情提供方")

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
