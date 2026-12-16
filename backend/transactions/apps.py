"""交易管理应用。"""

from django.apps import AppConfig


class TransactionsConfig(AppConfig):
    """管理交易、赎回回单与交易状态历史。"""

    name = "transactions"
    verbose_name = "交易管理"
