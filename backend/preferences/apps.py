"""用户偏好应用。"""

from django.apps import AppConfig


class PreferencesConfig(AppConfig):
    """账号级偏好独立于账本数据。"""

    name = "preferences"
    verbose_name = "用户偏好"
