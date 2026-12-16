from django.contrib.auth.models import User
from django.db import models

from channels.models import UserChannel


def channels_with_usage(user: User) -> models.QuerySet[UserChannel, UserChannel]:
    """一次查询标记所有引用，包括已作废的交易和已结束的定投计划。"""
    # 从反向关系取得引用表，直接按外键查询，不重复联接渠道表。
    transactions = UserChannel.transactions.field.model._base_manager
    plans = UserChannel.sip_plans.field.model._base_manager
    return (
        UserChannel.objects.filter(user=user)
        .select_related("preset")
        .annotate(
            is_used=models.Exists(transactions.filter(channel_id=models.OuterRef("pk")))
            | models.Exists(plans.filter(channel_id=models.OuterRef("pk")))
        )
    )


def promote_default(user: User) -> UserChannel | None:
    """没有可用的默认渠道时，把默认顺延给创建时间最早的非归档渠道。

    调用方须在同一事务中先锁定用户行，这也覆盖尚无渠道的情况。
    返回被补成默认的渠道，没有变更则返回 None。
    """
    available = UserChannel.objects.filter(user=user, is_archived=False)
    if available.filter(is_default=True).exists():
        return None
    candidate = available.order_by("created_at", "pk").first()
    if candidate is not None:
        candidate.is_default = True
        candidate.save(update_fields=["is_default"])
    return candidate
