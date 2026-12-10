"""持仓管理 API 接口。"""

from typing import Any, cast

from django.contrib.auth.models import User
from django.db import models
from rest_framework import generics, permissions, status
from rest_framework.request import Request
from rest_framework.response import Response

from portfolio.models import Asset, Channel
from portfolio.serializers import AssetSerializer, ChannelSerializer


def _current_user(request: Request) -> User:
    """当前登录用户（permission_classes 已保证不是匿名）。"""
    return cast(User, request.user)


class AssetListCreateView(generics.ListCreateAPIView[Asset]):
    """资产搜索与新建。

    GET  /api/assets/?q=     模糊匹配 code 与 name，分页
    POST /api/assets/        手工新建资产
    """

    serializer_class = AssetSerializer
    permission_classes = [permissions.IsAuthenticated]

    def get_queryset(self) -> models.QuerySet[Asset, Asset]:
        """按搜索词过滤。"""
        qs = Asset.objects.all()
        q = self.request.query_params.get("q")
        if q:
            qs = qs.filter(models.Q(code__icontains=q) | models.Q(name__icontains=q))
        return qs.order_by("code")

    def create(self, request: Request, *args: Any, **kwargs: Any) -> Response:
        """手工新建资产，code 重复返回 409。"""
        code = cast(dict[str, Any], request.data).get("code")
        if code and Asset.objects.filter(code=code).exists():
            return Response(
                {"detail": f"资产代码 {code} 已存在"},
                status=status.HTTP_409_CONFLICT,
            )
        return super().create(request, *args, **kwargs)


class ChannelListCreateView(generics.ListCreateAPIView[Channel]):
    """渠道列表与新建。

    GET  /api/channels/                按当前用户过滤，include_archived 默认 true
    POST /api/channels/                新建渠道；列表为空时自动设为默认
    """

    serializer_class = ChannelSerializer
    permission_classes = [permissions.IsAuthenticated]

    def get_queryset(self) -> models.QuerySet[Channel, Channel]:
        """按当前用户过滤。"""
        qs = Channel.objects.filter(user=_current_user(self.request))
        if self.request.query_params.get("include_archived", "1") != "1":
            qs = qs.filter(is_archived=False)
        return qs.order_by("-is_default", "name")

    def perform_create(  # type: ignore[override]
        self, serializer: ChannelSerializer
    ) -> None:
        """新建渠道：如果这是第一个渠道则自动设为默认。"""
        is_first = not Channel.objects.filter(user=_current_user(self.request)).exists()
        serializer.save(user=_current_user(self.request), is_default=is_first)


class ChannelDetailView(generics.RetrieveUpdateDestroyAPIView[Channel]):
    """渠道改名、设默认、归档、删除。

    PATCH  /api/channels/{id}/   改名 / 设默认 / 切换归档
    DELETE /api/channels/{id}/   删除：有引用（交易或定投计划）返回 409
    """

    serializer_class = ChannelSerializer
    permission_classes = [permissions.IsAuthenticated]

    def get_queryset(self) -> models.QuerySet[Channel, Channel]:
        """只返回当前用户的渠道。"""
        return Channel.objects.filter(user=_current_user(self.request))

    def perform_update(  # type: ignore[override]
        self, serializer: ChannelSerializer
    ) -> None:
        """改为默认时自动取消其他默认渠道。"""
        if serializer.validated_data.get("is_default"):
            Channel.objects.filter(user=_current_user(self.request), is_default=True).update(
                is_default=False
            )
        super().perform_update(serializer)

    def perform_destroy(self, instance: Channel) -> None:
        """检查引用后删除；删除默认渠道时顺延给最早的非归档渠道。"""
        if instance.sip_plans.exists() or instance.transactions.exists():
            raise PermissionError("该渠道有关联的定投计划或交易记录，只能归档")
        was_default = instance.is_default
        instance.delete()
        if was_default:
            next_default = (
                Channel.objects.filter(user=_current_user(self.request), is_archived=False)
                .order_by("created_at")
                .first()
            )
            if next_default:
                next_default.is_default = True
                next_default.save(update_fields=["is_default"])


class PermissionError(ValueError):
    """业务层权限异常，由自定义 handler 转为 409。"""

    pass
