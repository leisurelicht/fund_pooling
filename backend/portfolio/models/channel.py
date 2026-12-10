"""资产字典：基金与股票的基础信息，不带用户外键。

同一只基金在整个系统里只有一条 Asset 记录，不按用户隔离。
"""


from django.conf import settings
from django.db import models


class Channel(models.Model):
    """购买渠道（支付宝、天天基金、券商等），属于具体用户。"""

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="channels"
    )
    name = models.CharField(max_length=64)

    class Type(models.TextChoices):
        """渠道类别。"""

        THIRD_PARTY = "third_party", "第三方平台"
        BANK = "bank", "银行"
        BROKER = "broker", "券商"
        DIRECT = "direct", "直销"

    type = models.CharField(max_length=16, choices=Type.choices)

    is_default = models.BooleanField(default=False)
    is_archived = models.BooleanField(default=False)

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        """每个用户至多一个默认渠道。"""

        verbose_name = "渠道"
        verbose_name_plural = verbose_name
        ordering = ["-is_default", "name"]
        constraints = [
            models.UniqueConstraint(
                fields=["user"],
                condition=models.Q(is_default=True),
                name="unique_default_channel_per_user",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.user.username} → {self.name}"
