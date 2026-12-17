"""行情同步应用配置。"""

from django.apps import AppConfig


class QuoteSyncConfig(AppConfig):
    """按账本同步价格、汇率并记录任务状态。"""

    name = "quote_sync"
    verbose_name = "行情同步"
