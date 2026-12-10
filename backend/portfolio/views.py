"""持仓管理 API 接口。"""

from typing import Any, cast

from django.db import models
from rest_framework import generics, permissions, status
from rest_framework.request import Request
from rest_framework.response import Response

from portfolio.models import Asset
from portfolio.serializers import AssetSerializer


class AssetListCreateView(generics.ListCreateAPIView[Asset]):
    """资产搜索与新建。

    GET  /api/portfolio/assets/?q=     模糊匹配 code 与 name，分页
    POST /api/portfolio/assets/        手工新建资产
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
