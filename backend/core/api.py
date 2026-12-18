"""Shared request and pagination helpers for authenticated endpoints."""

from typing import Any, cast

from django.contrib.auth.models import User
from drf_spectacular.utils import OpenApiParameter
from rest_framework import serializers
from rest_framework.exceptions import APIException, NotFound, ValidationError
from rest_framework.pagination import PageNumberPagination
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.views import exception_handler

from core.errors import ConflictError, InvalidInputError, MissingRecordError
from core.permissions import USER_HEADER


def current_user(request: Request) -> User:
    """当前登录用户（permission_classes 已保证不是匿名）。"""
    return cast(User, request.user)


EXPECTED_USER_HEADER = OpenApiParameter(
    USER_HEADER,
    int,
    OpenApiParameter.HEADER,
    required=True,
    description="页面账号编号。缺失或与会话不符时返回 403，错误码为 session_user_changed。",
)


class StandardPagination(PageNumberPagination):
    """分页接口共用的每页条数上限。"""

    page_size_query_param = "page_size"
    max_page_size = 100


class AssetChannelFilterSerializer(serializers.Serializer[Any]):
    """交易和定投计划共同支持的资产与渠道筛选。"""

    asset_code = serializers.CharField(required=False, max_length=8)
    channel_id = serializers.IntegerField(required=False, min_value=1)
    pagination_params = frozenset({"page", "page_size", "format"})

    def validate(self, attrs: dict[str, Any]) -> dict[str, Any]:
        """拒绝未知筛选，避免把未筛选的第一条记录当成核对结果。"""
        unknown = self.initial_data.keys() - self.fields.keys() - self.pagination_params
        if unknown:
            raise serializers.ValidationError(dict.fromkeys(unknown, "不支持该筛选条件"))
        return attrs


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
