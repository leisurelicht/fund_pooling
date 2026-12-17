"""持仓管理应用的 AppConfig。"""

from django.apps import AppConfig


class PortfolioConfig(AppConfig):
    """持有区间、持仓估值、总览与个人资产详情。"""

    name = "portfolio"
    verbose_name = "持仓管理"
