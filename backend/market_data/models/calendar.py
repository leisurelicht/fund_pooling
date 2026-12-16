"""可维护的休市日期记录。"""

from django.db import models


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
