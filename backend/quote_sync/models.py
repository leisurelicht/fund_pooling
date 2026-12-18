"""账本最近一次行情同步的结果，随账本清空。"""

from django.conf import settings
from django.db import models


class QuoteSyncState(models.Model):
    """每个账本保留最后成功时间和最近一次同步的失败清单。"""

    user = models.OneToOneField(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="quote_sync_state"
    )
    price_synced_at = models.DateTimeField(null=True, blank=True)
    fx_synced_at = models.DateTimeField(null=True, blank=True)
    last_sync_failures = models.JSONField(default=list, blank=True)
    # A publication can have the same timestamp and failures as its predecessor.
    revision = models.PositiveBigIntegerField(default=0, editable=False)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        """同步结果由同步任务维护。"""

        verbose_name = "行情同步状态"
        verbose_name_plural = verbose_name

    def __str__(self) -> str:
        return f"{self.user.username} 的行情同步状态"
