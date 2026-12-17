"""注册收益分析。"""

from django.apps import AppConfig


class AnalyticsConfig(AppConfig):
    """投资者年化收益与日结快照分析。"""

    name = "analytics"
    verbose_name = "收益分析"
