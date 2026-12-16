"""随账号保留的外观与行情同步开关。"""

from typing import Self

from django.conf import settings
from django.contrib.auth.models import User
from django.db import models


class Theme(models.TextChoices):
    """显式主题或跟随当前设备。"""

    SYSTEM = "system", "跟随系统"
    LIGHT = "light", "浅色"
    DARK = "dark", "深色"


class UserPreferences(models.Model):
    """每位用户一份偏好，首次修改前使用模型默认值。"""

    user = models.OneToOneField(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="preferences"
    )
    price_sync_enabled = models.BooleanField(default=True)
    fx_sync_enabled = models.BooleanField(default=True)
    theme = models.CharField(max_length=10, choices=Theme.choices, default=Theme.SYSTEM)
    green_up = models.BooleanField(default=False)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        """限定后台或批量写入可使用的主题。"""

        verbose_name = "用户偏好"
        verbose_name_plural = verbose_name
        constraints = [
            models.CheckConstraint(
                condition=models.Q(theme__in=Theme.values), name="preferences_valid_theme"
            ),
        ]

    def __str__(self) -> str:
        return f"{self.user.username} 的偏好"

    @classmethod
    def for_user(cls, user: User) -> Self:
        """读取和定时同步均不需要创建默认记录。"""
        return cls.objects.filter(user=user).first() or cls(user=user)
