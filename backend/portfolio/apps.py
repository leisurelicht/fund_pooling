"""持仓管理应用的 AppConfig。"""

from django.apps import AppConfig


class PortfolioConfig(AppConfig):
    """持仓、估值、账本管理与行情同步。"""

    name = "portfolio"
    verbose_name = "持仓管理"
