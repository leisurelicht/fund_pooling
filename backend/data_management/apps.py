"""注册账本数据管理。"""

from django.apps import AppConfig


class DataManagementConfig(AppConfig):
    """按账号统计、清理和初始化个人账本。"""

    name = "data_management"
    verbose_name = "账本数据管理"
