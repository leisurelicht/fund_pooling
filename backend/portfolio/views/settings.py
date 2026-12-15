"""按当前账本读取和修改行情同步设置。"""

from django.contrib.auth.models import User
from django.db import transaction
from drf_spectacular.utils import extend_schema
from rest_framework import permissions
from rest_framework.parsers import JSONParser
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.views import APIView

from portfolio.api import current_user
from portfolio.models import UserSettings
from portfolio.serializers.settings import SettingsUpdateSerializer, UserSettingsSerializer


class SettingsView(APIView):
    """每个用户仅有一份数据源设置。"""

    permission_classes = [permissions.IsAuthenticated]
    parser_classes = [JSONParser]

    @extend_schema(responses=UserSettingsSerializer)
    def get(self, request: Request) -> Response:
        """首次访问时创建默认设置。"""
        settings, _ = UserSettings.objects.get_or_create(user=current_user(request))
        return Response(UserSettingsSerializer(settings).data)

    @extend_schema(request=SettingsUpdateSerializer, responses=UserSettingsSerializer)
    @transaction.atomic
    def patch(self, request: Request) -> Response:
        """只更新提交的开关，保留另一开关及同步任务写入的结果。"""
        changes = SettingsUpdateSerializer(data=request.data)
        changes.is_valid(raise_exception=True)
        # 与账本写入互斥，但允许首次 GET 或同步在提交时取得用户外键的 KEY SHARE。
        # 否则 PATCH 等待设置唯一键时，插入者也会等待本请求释放用户行。
        user = User.objects.select_for_update(no_key=True).get(pk=current_user(request).pk)
        settings, _ = UserSettings.objects.update_or_create(
            user=user, defaults=changes.validated_data
        )
        return Response(UserSettingsSerializer(settings).data)
