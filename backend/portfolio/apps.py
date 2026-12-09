"""持仓管理应用的 AppConfig。"""

from django.apps import AppConfig


class PortfolioConfig(AppConfig):
    """资产、价格、交易与定投等持仓域模型。"""

    name = "portfolio"
    verbose_name = "持仓管理"
