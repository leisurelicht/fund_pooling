"""共享汇率的分页查询、手工覆盖和删除。"""

from django.db import DataError, models
from django.http import Http404
from drf_spectacular.utils import OpenApiParameter, extend_schema, extend_schema_view
from rest_framework import generics, status
from rest_framework.request import Request
from rest_framework.response import Response

from core.api import EXPECTED_USER_HEADER, StandardPagination
from market_data.models import FxRate
from market_data.serializers.fx_rates import (
    FxPairSerializer,
    FxRateKeySerializer,
    FxRateSerializer,
    FxRateWriteSerializer,
)
from market_data.services.quotes import AutomaticRateError, delete_manual_rate, store_quotes


@extend_schema_view(
    get=extend_schema(
        parameters=[
            OpenApiParameter("base", str, description="三位大写外币代码，须与 quote 同时提供"),
            OpenApiParameter("quote", str, description="CNY，须与 base 同时提供"),
        ]
    )
)
@extend_schema(parameters=[EXPECTED_USER_HEADER])
class FxRateView(generics.ListAPIView[FxRate]):
    """所有账本共享人民币汇率。"""

    serializer_class = FxRateSerializer
    pagination_class = StandardPagination

    def get_queryset(self) -> models.QuerySet[FxRate, FxRate]:
        """同日按币种稳定排序，允许不筛选或指定完整币种对。"""
        rows = FxRate.objects.order_by("-date", "base", "quote")
        query = self.request.query_params
        if "base" in query or "quote" in query:
            pair = FxPairSerializer(data=query)
            pair.is_valid(raise_exception=True)
            rows = rows.filter(**pair.validated_data)
        return rows

    @extend_schema(request=FxRateWriteSerializer, responses=FxRateSerializer)
    def post(self, request: Request) -> Response:
        """手工值优先，不改动任何用户的同步时间。"""
        fields = FxRateWriteSerializer(data=request.data)
        fields.is_valid(raise_exception=True)
        rate = FxRate(source=FxRate.Source.MANUAL, **fields.validated_data)
        try:
            store_quotes(rates=[rate])
        except (DataError, ArithmeticError):
            return Response({"detail": "汇率回补超出可计算或存储范围"}, status=400)
        return Response(FxRateSerializer(rate).data)

    @extend_schema(parameters=[FxRateKeySerializer], responses={204: None})
    def delete(self, request: Request) -> Response:
        """删除手工行后允许下次同步按缺失日期补齐。"""
        key = FxRateKeySerializer(data=request.query_params)
        key.is_valid(raise_exception=True)
        try:
            delete_manual_rate(**key.validated_data)
        except FxRate.DoesNotExist as exc:
            raise Http404 from exc
        except AutomaticRateError:
            return Response({"detail": "自动同步的汇率不可删除"}, status=status.HTTP_409_CONFLICT)
        except (DataError, ArithmeticError):
            return Response({"detail": "汇率回补超出可计算或存储范围"}, status=400)
        return Response(status=status.HTTP_204_NO_CONTENT)
