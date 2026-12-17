"""Shared request and pagination helpers for authenticated endpoints."""

from typing import Any, cast

from django.contrib.auth.models import User
from drf_spectacular.utils import OpenApiParameter
from rest_framework import permissions, serializers
from rest_framework.exceptions import APIException, NotFound, ValidationError
from rest_framework.pagination import PageNumberPagination
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.views import APIView, exception_handler

from core.errors import ConflictError, InvalidInputError, MissingRecordError


def current_user(request: Request) -> User:
    """当前登录用户（permission_classes 已保证不是匿名）。"""
    return cast(User, request.user)


EXPECTED_USER_HEADER = OpenApiParameter(
    "X-User-Id",
    int,
    OpenApiParameter.HEADER,
    description="页面加载时的用户编号，仅用于检测不同标签页切换账号。",
)


class SameSessionUser(permissions.BasePermission):
    """前端提供页面所属账号时拒绝过期请求，数据归属仍由会话决定。"""

    message = "登录账号已变化，请刷新页面"

    def has_permission(self, request: Request, view: APIView) -> bool:
        """同一浏览器的不同标签页可能共享已切换的会话。"""
        expected = request.headers.get(EXPECTED_USER_HEADER.name)
        return expected is None or expected == str(request.user.pk)


class StandardPagination(PageNumberPagination):
    """分页接口共用的每页条数上限。"""

    page_size_query_param = "page_size"
    max_page_size = 100


class AssetChannelFilterSerializer(serializers.Serializer[Any]):
    """交易和定投计划共同支持的资产与渠道筛选。"""

    asset_code = serializers.CharField(required=False, max_length=8)
    channel_id = serializers.IntegerField(required=False, min_value=1)


def handle_exception(exc: Exception, context: dict[str, Any]) -> Response | None:
    """Map business failures at the HTTP boundary and retain DRF's standard error handling."""
    if isinstance(exc, InvalidInputError):
        exc = ValidationError(exc.detail)
    elif isinstance(exc, ConflictError):
        conflict = APIException(exc.detail)
        conflict.status_code = 409
        exc = conflict
    elif isinstance(exc, MissingRecordError):
        exc = NotFound(exc.detail)
    return exception_handler(exc, context)
