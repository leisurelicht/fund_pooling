"""全局渠道目录与用户账本内的渠道。"""

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models


class Channel(models.Model):
    """公共预置目录，只由后台维护。"""

    class Type(models.TextChoices):
        """渠道类别。"""

        THIRD_PARTY = "third_party", "第三方平台"
        BANK = "bank", "银行"
        BROKER = "broker", "券商"
        DIRECT = "direct", "直销"

    name = models.CharField("平台名称", max_length=64, unique=True)
    type = models.CharField("渠道类型", max_length=16, choices=Type.choices)

    class Meta:
        """公共目录按类型与名称排序。"""

        verbose_name = "预置渠道"
        verbose_name_plural = verbose_name
        ordering = ["type", "name"]

    def __str__(self) -> str:
        return self.name


class UserChannel(models.Model):
    """交易和定投引用的个人渠道。私有渠道的名称与类型只存在于本表。"""

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="channels"
    )
    preset = models.ForeignKey(
        Channel,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="subscriptions",
        verbose_name="系统预置",
        help_text="自定义私有渠道时留空。",
    )
    name = models.CharField("私有名称或别名", max_length=64, blank=True)
    type = models.CharField(
        "私有渠道类型",
        max_length=16,
        choices=Channel.Type.choices,
        blank=True,
        help_text="预置渠道自动使用平台类型。",
    )
    is_default = models.BooleanField(default=False)
    is_archived = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        """一个用户对同一个预置平台只保留一份配置，归档后仍占用。"""

        verbose_name = "用户渠道"
        verbose_name_plural = verbose_name
        ordering = ["-is_default", "name"]
        constraints = [
            models.UniqueConstraint(fields=["user", "preset"], name="unique_user_channel_preset"),
            models.CheckConstraint(
                condition=(models.Q(preset__isnull=True) & ~models.Q(name=""))
                | models.Q(preset__isnull=False, type=""),
                name="user_channel_source",
            ),
            models.CheckConstraint(
                condition=~models.Q(is_archived=True, is_default=True),
                name="archived_channel_not_default",
            ),
            models.UniqueConstraint(
                fields=["user"],
                condition=models.Q(is_default=True),
                name="unique_default_channel_per_user",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.user.username} → {self.display_name}"

    def clean(self) -> None:
        """后台也遵守私有渠道必填、预置渠道类型只读的规则。"""
        super().clean()
        if self.is_archived:
            self.is_default = False
        if self.preset_id:
            if self.type:
                raise ValidationError({"type": "预置渠道的类型由系统维护，请留空。"})
        elif not self.name.strip() or not self.type:
            raise ValidationError("私有渠道需要填写名称和类型。")

    @property
    def display_name(self) -> str:
        """预置渠道未设别名时跟随平台名称。"""
        return self.name or (self.preset.name if self.preset else "")

    @property
    def display_type(self) -> str:
        """预置渠道始终跟随平台类型。"""
        return self.preset.type if self.preset else self.type

    @property
    def alias(self) -> str:
        """别名只属于预置渠道的个人配置。"""
        return self.name if self.preset_id else ""
