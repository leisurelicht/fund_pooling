"""Daily snapshot history and explicit range recalculation."""

from datetime import date
from typing import Any

from django.db import models
from drf_spectacular.utils import OpenApiParameter, extend_schema
from rest_framework import generics, permissions
from rest_framework.exceptions import ValidationError
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.views import APIView

from portfolio.api import current_user
from portfolio.domain.snapshots import recalculate_range
from portfolio.models import DailySnapshot
from portfolio.serializers import (
    RecalculateResultSerializer,
    SnapshotRangeSerializer,
    SnapshotSerializer,
)


class SnapshotRecalculateView(APIView):
    """按当前账本和用户确认的日期区间重新结算。"""

    permission_classes = [permissions.IsAuthenticated]

    @extend_schema(request=SnapshotRangeSerializer, responses=RecalculateResultSerializer)
    def post(self, request: Request) -> Response:
        """覆盖已有快照，补齐缺失日期，并按日返回结果。"""
        interval = SnapshotRangeSerializer(data=request.data)
        interval.is_valid(raise_exception=True)
        dates = interval.validated_data
        result = recalculate_range(current_user(request), dates["from_date"], dates["to_date"])
        return Response(RecalculateResultSerializer(result).data)


class SnapshotListView(generics.ListAPIView[DailySnapshot]):
    """Return only stored daily results, including incomplete valuations, in chronological order."""

    permission_classes = [permissions.IsAuthenticated]
    serializer_class = SnapshotSerializer
    pagination_class = None

    @extend_schema(parameters=[OpenApiParameter("from", date), OpenApiParameter("to", date)])
    def get(self, request: Request, *args: Any, **kwargs: Any) -> Response:
        """Read a closed date interval without recalculating data."""
        return super().get(request, *args, **kwargs)

    def get_queryset(self) -> models.QuerySet[DailySnapshot, DailySnapshot]:
        """Validate optional inclusive bounds and restrict the series to the authenticated user."""
        days = {}
        for name in ("from", "to"):
            raw = self.request.query_params.get(name)
            if raw is not None:
                try:
                    days[name] = date.fromisoformat(raw)
                except ValueError as exc:
                    raise ValidationError({name: "请填写有效日期 YYYY-MM-DD"}) from exc
        if "from" in days and "to" in days and days["from"] > days["to"]:
            raise ValidationError({"to": "结束日期不能早于开始日期"})
        qs = DailySnapshot.objects.filter(user=current_user(self.request)).order_by("date")
        if "from" in days:
            qs = qs.filter(date__gte=days["from"])
        if "to" in days:
            qs = qs.filter(date__lte=days["to"])
        return qs
