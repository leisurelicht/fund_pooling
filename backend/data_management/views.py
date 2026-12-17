"""个人账本的只读预览与用户确认后的清空。"""

from django.db import DatabaseError
from drf_spectacular.utils import extend_schema
from rest_framework import permissions, status
from rest_framework.parsers import JSONParser
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.views import APIView

from core.api import EXPECTED_USER_HEADER, SameSessionUser, current_user
from data_management.serializers import DATA_COUNTS, DataClearSerializer
from data_management.services import clear_data, data_stats


class DataStatsView(APIView):
    """只读预览本人的账本数据。"""

    permission_classes = [permissions.IsAuthenticated, SameSessionUser]

    @extend_schema(parameters=[EXPECTED_USER_HEADER], responses=DATA_COUNTS)
    def get(self, request: Request) -> Response:
        """按清空范围统计，不为首次访问新建任何记录。"""
        return Response(data_stats(current_user(request)), headers={"Cache-Control": "no-store"})


class DataClearView(APIView):
    """清空当前账本，保留账号、偏好、公共目录及全部共享行情。"""

    permission_classes = [permissions.IsAuthenticated, SameSessionUser]
    parser_classes = [JSONParser]

    @extend_schema(
        parameters=[EXPECTED_USER_HEADER], request=DataClearSerializer, responses=DATA_COUNTS
    )
    def post(self, request: Request) -> Response:
        """确认账号和口令后删除，任一表操作失败时整个事务回滚。"""
        user = current_user(request)
        form = DataClearSerializer(data=request.data, context={"user": user})
        form.is_valid(raise_exception=True)
        try:
            counts = clear_data(user)
        except DatabaseError:
            return Response(
                {"detail": "账本清空失败，请重新核对账本后重试"},
                status=status.HTTP_503_SERVICE_UNAVAILABLE,
            )
        return Response(counts, headers={"Cache-Control": "no-store"})
