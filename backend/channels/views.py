"""预置渠道目录与当前账本的购买渠道。"""

from typing import Any

from django.db import models
from django.db.models.functions import Coalesce, NullIf
from drf_spectacular.utils import OpenApiParameter, extend_schema, extend_schema_view
from rest_framework import generics, serializers, status
from rest_framework.exceptions import APIException
from rest_framework.request import Request
from rest_framework.response import Response

from accounts.locks import locked_book
from channels.models import Channel, UserChannel
from channels.serializers import (
    ChannelSerializer,
    UserChannelSerializer,
    UserChannelWriteSerializer,
)
from channels.services import channels_with_usage, promote_default
from core.api import EXPECTED_USER_HEADER, StandardPagination, current_user
from core.serializers import ErrorSerializer


class ChannelInUseError(APIException):
    """渠道仍被交易或定投引用，不能删除。"""

    status_code = status.HTTP_409_CONFLICT
    default_detail = "该渠道有关联的定投计划或交易记录，只能归档"
    default_code = "channel_in_use"


class PresetAlreadyAdded(APIException):
    """重复添加时保留已有渠道及全部关联。"""

    status_code = status.HTTP_409_CONFLICT
    default_code = "preset_already_added"


@extend_schema(parameters=[EXPECTED_USER_HEADER])
class PresetListView(generics.ListAPIView[Channel]):
    """只读系统目录。已添加和已归档状态只反映当前账本。"""

    serializer_class = ChannelSerializer
    pagination_class = None

    def get_queryset(self) -> models.QuerySet[Channel, Channel]:
        """在联接条件中限定用户，其他用户的添加记录不影响目录。"""
        return Channel.objects.alias(
            mine=models.FilteredRelation(
                "subscriptions",
                condition=models.Q(subscriptions__user=current_user(self.request)),
            )
        ).annotate(
            user_channel_id=models.F("mine__id"),
            is_archived=Coalesce("mine__is_archived", False),
        )


class UserChannelView(generics.GenericAPIView[UserChannel]):
    """统一个人渠道的可见范围和读写字段。"""

    def get_queryset(self) -> models.QuerySet[UserChannel, UserChannel]:
        """只返回当前用户的渠道。"""
        return channels_with_usage(current_user(self.request))

    def get_serializer_class(self) -> type[serializers.BaseSerializer[UserChannel]]:
        """请求只接受该来源允许的字段，响应使用完整展示值。"""
        if self.request.method in {"POST", "PATCH", "PUT"}:
            return UserChannelWriteSerializer
        return UserChannelSerializer


@extend_schema_view(
    get=extend_schema(
        parameters=[
            OpenApiParameter("include_archived", bool, default=True, description="包含已归档渠道")
        ],
    ),
    post=extend_schema(
        description="传 preset_id 和可选的 alias 添加预置平台，或传 name 和 type 创建私有渠道。"
        "首个可用渠道自动设为默认，切换默认请使用 PATCH。"
        "重复添加同一预置平台返回 409，已归档的渠道请用原个人渠道 ID 恢复。",
        responses={201: UserChannelSerializer, 409: ErrorSerializer},
    ),
)
@extend_schema(parameters=[EXPECTED_USER_HEADER])
class ChannelListCreateView(UserChannelView, generics.ListCreateAPIView[UserChannel]):
    """分页列出个人渠道，或通过 preset_id 添加预置渠道、通过名称和类型创建私有渠道。"""

    pagination_class = StandardPagination

    def get_queryset(self) -> models.QuerySet[UserChannel, UserChannel]:
        """按默认、显示名称、主键稳定排序。"""
        qs = super().get_queryset()
        if self.request.query_params.get("include_archived", "1").lower() not in {"1", "true"}:
            qs = qs.filter(is_archived=False)
        title = Coalesce(NullIf("name", models.Value("")), "preset__name")
        return qs.order_by("-is_default", title, "pk")

    def perform_create(self, serializer: UserChannelWriteSerializer) -> None:  # type: ignore[override]
        """先锁账本再检查重复，首次添加也能按用户串行决定默认渠道。"""
        with locked_book(current_user(self.request).pk) as user:
            if preset_id := serializer.validated_data.get("preset_id"):
                if not Channel.objects.select_for_update().filter(pk=preset_id).exists():
                    raise serializers.ValidationError({"preset_id": "预置渠道不存在，请刷新后重试"})
                previous = UserChannel.objects.filter(user=user, preset_id=preset_id).first()
                if previous:
                    raise PresetAlreadyAdded(
                        "该渠道已归档，请恢复原渠道" if previous.is_archived else "已添加该预置渠道"
                    )
            channel = serializer.save(user=user, is_default=False)
            if promote_default(user) == channel:
                channel.is_default = True


@extend_schema_view(
    put=extend_schema(responses=UserChannelSerializer),
    patch=extend_schema(responses=UserChannelSerializer),
    delete=extend_schema(responses={204: None, 409: ErrorSerializer}),
)
@extend_schema(parameters=[EXPECTED_USER_HEADER])
class ChannelDetailView(UserChannelView, generics.RetrieveUpdateDestroyAPIView[UserChannel]):
    """按个人渠道 ID 修改别名、私有信息、默认及归档状态，或删除未使用的渠道。"""

    def update(self, request: Request, *args: Any, **kwargs: Any) -> Response:
        """与记账共用用户锁，先锁再读，避免旧状态覆盖并发修改。"""
        with locked_book(current_user(request).pk):
            return super().update(request, *args, **kwargs)

    def destroy(self, request: Request, *args: Any, **kwargs: Any) -> Response:
        """在用户锁内检查引用并删除。"""
        with locked_book(current_user(request).pk):
            return super().destroy(request, *args, **kwargs)

    def perform_update(self, serializer: UserChannelWriteSerializer) -> None:  # type: ignore[override]
        """切换默认前释放原默认标记，归档后补齐可用默认渠道。"""
        user = current_user(self.request)
        if serializer.validated_data.get("is_default"):
            UserChannel.objects.filter(user=user, is_default=True).update(is_default=False)
        channel = serializer.save()
        if promote_default(user) == channel:
            channel.is_default = True

    def perform_destroy(self, instance: UserChannel) -> None:
        """只删除个人配置，预置渠道留在公共目录中。"""
        if instance.sip_plans.exists() or instance.transactions.exists():
            raise ChannelInUseError
        instance.delete()
        promote_default(current_user(self.request))
