"""定投管理应用。"""

from django.apps import AppConfig


class SipsConfig(AppConfig):
    """管理定投计划、执行历史和补位核对。"""

    name = "sips"
    verbose_name = "定投管理"
