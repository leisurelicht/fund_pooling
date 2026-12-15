"""Channel ownership, default selection and archival."""

from typing import Any, cast

from django.contrib.auth.models import User
from django.db import models, transaction
from rest_framework import generics, permissions, status
from rest_framework.exceptions import APIException
from rest_framework.request import Request
from rest_framework.response import Response

from portfolio.api import LedgerPagination, current_user
from portfolio.domain.ledger_writes import lock_book
from portfolio.models import Channel, SIPPlan, Transaction
from portfolio.serializers import ChannelSerializer


def _channels_with_usage(user: User) -> models.QuerySet[Channel, Channel]:
    """一次查询标记所有引用，包括已作废的交易和已结束的定投计划。"""
    return Channel.objects.filter(user=user).annotate(
        is_used=models.Exists(Transaction.objects.filter(channel_id=models.OuterRef("pk")))
        | models.Exists(SIPPlan.objects.filter(channel_id=models.OuterRef("pk")))
    )


def _promote_default(user: User) -> Channel | None:
    """没有可用的默认渠道时，把默认顺延给创建时间最早的非归档渠道。

    归档、取消归档、删除都会让「默认」失效，统一走这里补齐，避免出现
    「归档渠道仍是默认」或「有可用渠道却没有默认」的状态。历史数据里若已存在
    「归档的默认渠道」，这里顺带清掉默认标记再补一个。

    返回被补成默认的渠道（没有补则返回 None），调用方据此同步响应体。
    """
    if Channel.objects.filter(user=user, is_default=True, is_archived=False).exists():
        return None
    # 唯一约束只允许一个默认渠道，先把落在归档渠道上的默认标记清掉才能补新的
    Channel.objects.filter(user=user, is_default=True).update(is_default=False)
    candidate = (
        Channel.objects.filter(user=user, is_archived=False).order_by("created_at", "pk").first()
    )
    if candidate is not None:
        candidate.is_default = True
        candidate.save(update_fields=["is_default"])
    return candidate


class ChannelInUseError(APIException):
    """渠道仍被交易或定投引用，不能删除（409）。"""

    status_code = status.HTTP_409_CONFLICT
    default_detail = "该渠道有关联的定投计划或交易记录，只能归档"
    default_code = "channel_in_use"


class ChannelListCreateView(generics.ListCreateAPIView[Channel]):
    """渠道列表与新建。

    GET  /api/portfolio/channels/                按当前用户过滤，include_archived 默认 true
    POST /api/portfolio/channels/                新建渠道；列表为空时自动设为默认
    """

    serializer_class = ChannelSerializer
    pagination_class = LedgerPagination
    permission_classes = [permissions.IsAuthenticated]

    def get_queryset(self) -> models.QuerySet[Channel, Channel]:
        """按当前用户过滤。"""
        qs = _channels_with_usage(current_user(self.request))
        if self.request.query_params.get("include_archived", "1").lower() not in {"1", "true"}:
            qs = qs.filter(is_archived=False)
        # 允许同名重建，跨页时用主键固定同名渠道的相对位置。
        return qs.order_by("-is_default", "name", "pk")

    @transaction.atomic
    def perform_create(  # type: ignore[override]
        self, serializer: ChannelSerializer
    ) -> None:
        """新建渠道：默认由服务端推导，用户还没有默认时自动补一个。

        ``is_default`` 可写但不由客户端决定（否则会撞唯一约束），因此强制先写
        false，再交给 ``_promote_default`` 补齐。
        """
        user = lock_book(current_user(self.request).pk)
        channel = serializer.save(user=user, is_default=False)
        promoted = _promote_default(user)
        if promoted is not None and promoted.pk == channel.pk:
            channel.is_default = True


class ChannelDetailView(generics.RetrieveUpdateDestroyAPIView[Channel]):
    """渠道改名、设默认、归档、删除。

    PATCH  /api/portfolio/channels/{id}/   改名 / 设默认 / 切换归档
    DELETE /api/portfolio/channels/{id}/   删除：有引用（交易或定投计划）返回 409

    默认渠道必须指向未归档渠道：归档默认渠道时自动顺延给最早的非归档渠道，
    归档渠道不能设为默认，默认渠道也不能直接取消。
    """

    serializer_class = ChannelSerializer
    permission_classes = [permissions.IsAuthenticated]

    def get_queryset(self) -> models.QuerySet[Channel, Channel]:
        """只返回当前用户的渠道。"""
        return _channels_with_usage(current_user(self.request))

    @transaction.atomic
    def update(self, request: Request, *args: Any, **kwargs: Any) -> Response:
        """Serialize archival and default changes with entries before reading the channel."""
        lock_book(current_user(request).pk)
        return super().update(request, *args, **kwargs)

    @transaction.atomic
    def destroy(self, request: Request, *args: Any, **kwargs: Any) -> Response:
        """Check references and delete under the same owner lock as transaction creation."""
        lock_book(current_user(request).pk)
        return super().destroy(request, *args, **kwargs)

    def perform_update(  # type: ignore[override]
        self, serializer: ChannelSerializer
    ) -> None:
        """改为默认时取消其他默认；归档默认渠道时把默认顺延出去。"""
        user = current_user(self.request)
        instance = cast(Channel, serializer.instance)
        was_default = instance.is_default
        if serializer.validated_data.get("is_default"):
            Channel.objects.filter(user=user, is_default=True).exclude(pk=instance.pk).update(
                is_default=False
            )
        channel = serializer.save()
        if was_default and channel.is_archived:
            channel.is_default = False
            channel.save(update_fields=["is_default"])
        promoted = _promote_default(user)
        if promoted is not None and promoted.pk == channel.pk:
            channel.is_default = True

    def perform_destroy(self, instance: Channel) -> None:
        """检查引用后删除；删除默认渠道时默认顺延给最早的非归档渠道。"""
        if instance.sip_plans.exists() or instance.transactions.exists():
            raise ChannelInUseError
        user = current_user(self.request)
        instance.delete()
        _promote_default(user)
