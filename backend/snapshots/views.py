"""Daily snapshot history, background status and manual range recalculation."""

from datetime import date, timedelta
from typing import Any

from django.db import models
from django.utils import timezone
from drf_spectacular.utils import OpenApiParameter, extend_schema
from rest_framework import generics, permissions
from rest_framework.exceptions import ValidationError
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.views import APIView

from core.api import EXPECTED_USER_HEADER, SameSessionUser, current_user
from snapshots.models import DailySnapshot, SnapshotRebuild
from snapshots.ranges import recalculate_ranges
from snapshots.rebuilds import recalculate_range
from snapshots.serializers import (
    RebuildStatusSerializer,
    RecalculateResultSerializer,
    SnapshotRangeSerializer,
    SnapshotSerializer,
)

REBUILD_DELAY = timedelta(minutes=2)


@extend_schema(parameters=[EXPECTED_USER_HEADER])
class SnapshotRebuildStatusView(APIView):
    """Report the remaining history for this account without starting a job on a read."""

    permission_classes = [permissions.IsAuthenticated, SameSessionUser]

    @extend_schema(responses=RebuildStatusSerializer)
    def get(self, request: Request) -> Response:
        """Offer manual recovery if a worker failed or stopped making progress."""
        user = current_user(request)
        job = SnapshotRebuild.objects.filter(user=user).first()
        if not job:
            # A scheduled repair can finish between polls. Include opening references:
            # creating one can turn an unavailable first day's return into a value.
            history = DailySnapshot.objects.filter(user=user).aggregate(
                settled_count=models.Count("pk", filter=models.Q(pending_close=False)),
                history_updated_at=models.Max("updated_at"),
            )
            return Response({"status": "idle", "ranges": [], "error": "", **history})
        if job.from_date is None:
            return Response(
                RebuildStatusSerializer(
                    {
                        "status": "syncing",
                        "ranges": [{"from_date": job.quote_from, "to_date": job.quote_to}],
                        "error": "",
                    }
                ).data
            )
        status = "pending"
        if job.error:
            status = "failed"
        elif timezone.now() - job.updated_at > REBUILD_DELAY:
            status = "delayed"
        ranges = recalculate_ranges(job.user_id, job.from_date)
        return Response(
            RebuildStatusSerializer({"status": status, "ranges": ranges, "error": job.error}).data
        )


@extend_schema(parameters=[EXPECTED_USER_HEADER])
class SnapshotRecalculateView(APIView):
    """按当前账本和用户确认的日期区间重新结算。"""

    permission_classes = [permissions.IsAuthenticated, SameSessionUser]

    @extend_schema(request=SnapshotRangeSerializer, responses=RecalculateResultSerializer)
    def post(self, request: Request) -> Response:
        """覆盖已有快照，补齐缺失日期，并按日返回结果。"""
        interval = SnapshotRangeSerializer(data=request.data)
        interval.is_valid(raise_exception=True)
        dates = interval.validated_data
        result = recalculate_range(current_user(request), dates["from_date"], dates["to_date"])
        return Response(RecalculateResultSerializer(result).data)


@extend_schema(parameters=[EXPECTED_USER_HEADER])
class SnapshotListView(generics.ListAPIView[DailySnapshot]):
    """Return only stored daily results, including incomplete valuations, in chronological order."""

    permission_classes = [permissions.IsAuthenticated, SameSessionUser]
    serializer_class = SnapshotSerializer
    pagination_class = None

    @extend_schema(parameters=[OpenApiParameter("from", date), OpenApiParameter("to", date)])
    def get(self, request: Request, *args: Any, **kwargs: Any) -> Response:
        """Read stored days without exposing the opening reference as a day of activity."""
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
        qs = DailySnapshot.objects.filter(
            user=current_user(self.request), baseline_only=False
        ).order_by("date")
        if "from" in days:
            qs = qs.filter(date__gte=days["from"])
        if "to" in days:
            qs = qs.filter(date__lte=days["to"])
        return qs
