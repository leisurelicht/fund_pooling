"""Shared asset search and creation."""

from typing import Any

from django.db import models
from drf_spectacular.utils import extend_schema
from rest_framework import generics, status
from rest_framework.request import Request
from rest_framework.response import Response

from core.api import EXPECTED_USER_HEADER
from market_data.models import Asset
from market_data.serializers.assets import AssetSerializer


@extend_schema(parameters=[EXPECTED_USER_HEADER])
class AssetListCreateView(generics.ListCreateAPIView[Asset]):
    """资产搜索与新建。

    GET  /api/market-data/assets/?q=     模糊匹配 code 与 name，分页
    POST /api/market-data/assets/        手工新建资产
    """

    serializer_class = AssetSerializer

    def get_queryset(self) -> models.QuerySet[Asset, Asset]:
        """精确代码排在所有模糊结果之前，其余结果按代码稳定分页。"""
        qs = Asset.objects.all()
        q = self.request.query_params.get("q", "").strip()
        if q:
            matches = qs.filter(models.Q(code__icontains=q) | models.Q(name__icontains=q))
            return matches.order_by(models.Case(models.When(code=q, then=0), default=1), "code")
        return qs.order_by("code")

    def create(self, request: Request, *args: Any, **kwargs: Any) -> Response:
        """手工新建资产，code 重复返回 409。"""
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        fields = dict(serializer.validated_data)
        code = fields.pop("code")
        asset, created = Asset.objects.get_or_create(code=code, defaults=fields)
        if not created:
            return Response({"detail": f"资产代码 {code} 已存在"}, status=status.HTTP_409_CONFLICT)
        return Response(self.get_serializer(asset).data, status=status.HTTP_201_CREATED)
