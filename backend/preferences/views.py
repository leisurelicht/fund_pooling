"""读取和部分更新当前登录用户的偏好。"""

from drf_spectacular.utils import extend_schema
from rest_framework import permissions
from rest_framework.parsers import JSONParser
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.views import APIView

from core.api import EXPECTED_USER_HEADER, SameSessionUser, current_user
from preferences.models import UserPreferences
from preferences.serializers import PreferencesSerializer


@extend_schema(parameters=[EXPECTED_USER_HEADER])
class PreferencesView(APIView):
    """按登录会话隔离偏好，旧标签页不能修改新账号。"""

    permission_classes = [permissions.IsAuthenticated, SameSessionUser]
    parser_classes = [JSONParser]

    @extend_schema(responses=PreferencesSerializer)
    def get(self, request: Request) -> Response:
        """返回完整偏好，读取默认值不会写入数据库。"""
        preferences = UserPreferences.for_user(current_user(request))
        return Response(
            PreferencesSerializer(preferences).data, headers={"Cache-Control": "no-store"}
        )

    @extend_schema(request=PreferencesSerializer, responses=PreferencesSerializer)
    def patch(self, request: Request) -> Response:
        """按用户唯一键串行更新指定字段，保留其他设备修改的偏好。"""
        changes = PreferencesSerializer(data=request.data, partial=True)
        changes.is_valid(raise_exception=True)
        preferences, _ = UserPreferences.objects.update_or_create(
            user=current_user(request), defaults=changes.validated_data
        )
        return Response(
            PreferencesSerializer(preferences).data, headers={"Cache-Control": "no-store"}
        )
