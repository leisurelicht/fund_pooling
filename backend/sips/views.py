"""SIP plan listing, creation and updates."""

from collections.abc import Mapping
from typing import Any
from uuid import UUID

from django.core.paginator import Paginator
from django.utils import timezone
from drf_spectacular.utils import OpenApiParameter, extend_schema, extend_schema_view
from rest_framework import generics, serializers
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.utils.urls import remove_query_param
from rest_framework.views import APIView

from accounts.locks import locked_book
from core.api import (
    EXPECTED_USER_HEADER,
    StandardPagination,
    current_user,
)
from core.db import consistent_read
from market_data.calendar import SHANGHAI, is_trading_day
from sips.models import SIPCreateRequest, SIPPlan
from sips.queries import PlanRow, plan_row, plan_rows
from sips.serializers import (
    SIPConfirmSerializer,
    SIPCreateRequestSerializer,
    SIPCreateSerializer,
    SIPPlanFilterSerializer,
    SIPPlanSerializer,
    SIPUpdateSerializer,
)
from sips.services.creation import (
    cancel_create,
    confirm_create,
    get_create_request,
    register_create,
)
from sips.services.plans import plan_for_update, should_update_plan, update_plan


@extend_schema(parameters=[EXPECTED_USER_HEADER])
class SIPCreateRequestsView(APIView):
    """登记新建条款，或读取当前账本仍可处理的请求。"""

    @extend_schema(responses=SIPCreateRequestSerializer(many=True))
    def get(self, request: Request) -> Response:
        """重新打开页面只恢复待确认请求，不触发扣款或创建计划。"""
        pending = SIPCreateRequest.objects.filter(
            user=current_user(request),
            plan__isnull=True,
            cancelled_at__isnull=True,
            expires_at__gt=timezone.now(),
        ).order_by("-created_at", "pk")
        return Response(
            SIPCreateRequestSerializer(pending, many=True).data,
        )

    @extend_schema(
        request=SIPCreateSerializer,
        parameters=[
            OpenApiParameter("Idempotency-Key", UUID, OpenApiParameter.HEADER, required=True)
        ],
        responses={201: SIPCreateRequestSerializer, 200: SIPCreateRequestSerializer},
    )
    def post(self, request: Request) -> Response:
        """原键重试返回原请求及最新状态，登记本身不会创建计划。"""
        key = serializers.UUIDField().run_validation(request.headers.get("Idempotency-Key"))
        inputs = SIPCreateSerializer(data=request.data)
        inputs.is_valid(raise_exception=True)
        with locked_book(current_user(request).pk) as user:
            intent, created = register_create(user, key, inputs.validated_data)
            return Response(SIPCreateRequestSerializer(intent).data, status=201 if created else 200)


@extend_schema(parameters=[EXPECTED_USER_HEADER])
class SIPCreateRequestView(APIView):
    """核对或放弃指定的新建请求。"""

    @extend_schema(responses=SIPCreateRequestSerializer)
    def get(self, request: Request, pk: UUID) -> Response:
        """确认回执丢失时可据此定位已建计划。"""
        intent = get_create_request(current_user(request), pk)
        return Response(SIPCreateRequestSerializer(intent).data)

    @extend_schema(responses=SIPCreateRequestSerializer)
    def delete(self, request: Request, pk: UUID) -> Response:
        """保留已放弃的登记键以拒绝迟到的确认，不删除已建计划。"""
        with locked_book(current_user(request).pk) as user:
            return Response(SIPCreateRequestSerializer(cancel_create(user, pk)).data)


class SIPPlanPagination(StandardPagination):
    """在定投分页契约中声明整个筛选结果的状态。"""

    def get_page_number(self, request: Request, paginator: "Paginator[PlanRow]") -> int | str:
        """Find a saved card only within the owner's already filtered and sorted result."""
        locate = request.query_params.get("locate")
        if locate is not None:
            target = serializers.IntegerField(min_value=1).run_validation(locate)
            if self.page_query_param in request.query_params:
                return super().get_page_number(request, paginator)
            for index, row in enumerate(paginator.object_list):
                if row.plan.pk == target:
                    return 1 + index // paginator.per_page
        return super().get_page_number(request, paginator)

    def get_paginated_response(self, data: Any) -> Response:
        """Return the located page and ordinary links for subsequent browsing."""
        response = super().get_paginated_response(data)
        assert self.request is not None and self.page is not None
        if "locate" in self.request.query_params:
            response.data["page"] = self.page.number
            for key in ("next", "previous"):
                if link := response.data[key]:
                    response.data[key] = remove_query_param(link, "locate")
        return response

    def get_paginated_response_schema(self, schema: dict[str, Any]) -> dict[str, Any]:
        """描述分页前的全量计划状态和到期未确认计划数。"""
        result = super().get_paginated_response_schema(schema)
        result["properties"]["page"] = {"type": "integer", "description": "定位卡片时的页码"}
        result["required"].extend(("all_ended", "due_plan_count", "calendar_expired"))
        result["properties"]["calendar_expired"] = {
            "type": "boolean",
            "description": "上海当前业务日的中国交易日历是否降级为工作日判断。",
        }
        result["properties"]["due_plan_count"] = {
            "type": "integer",
            "minimum": 0,
            "description": "当前账本匹配筛选条件且有到期未确认交易的计划数。",
        }
        result["properties"]["all_ended"] = {
            "type": "boolean",
            "description": "当前账本中匹配筛选条件的计划非空且全部已结束。",
        }
        return result


@extend_schema_view(
    get=extend_schema(
        parameters=[
            SIPPlanFilterSerializer,
            OpenApiParameter("locate", int, description="定位计划所在页"),
        ]
    )
)
@extend_schema(parameters=[EXPECTED_USER_HEADER])
class SIPPlanListView(generics.ListAPIView[Any]):
    """定投计划列表，包括可补记历史扣款的已暂停和已结束计划。"""

    serializer_class = SIPPlanSerializer
    pagination_class = SIPPlanPagination

    @consistent_read()
    def list(self, request: Request, *args: Any, **kwargs: Any) -> Response:
        """Paginate only after the complete set has been sorted by its scheduled dates."""
        today = timezone.localdate(timezone=SHANGHAI)
        filters = SIPPlanFilterSerializer(data=request.query_params)
        filters.is_valid(raise_exception=True)
        rows = plan_rows(current_user(request), today, **filters.validated_data)
        page = self.paginate_queryset(rows)
        response = self.get_paginated_response(self.get_serializer(page, many=True).data)
        response.data["all_ended"] = bool(rows) and all(
            row.plan.status == SIPPlan.Status.ENDED for row in rows
        )
        response.data["due_plan_count"] = sum(row.history.due_unconfirmed > 0 for row in rows)
        response.data["calendar_expired"] = is_trading_day("CN", today, with_status=True).expired
        return response

    @extend_schema(
        request=SIPConfirmSerializer,
        responses={201: SIPPlanSerializer, 200: SIPPlanSerializer},
    )
    def post(self, request: Request) -> Response:
        """仅确认已登记请求。同一请求重复确认返回同一计划的当前状态。"""
        inputs = SIPConfirmSerializer(data=request.data)
        inputs.is_valid(raise_exception=True)
        with locked_book(current_user(request).pk) as user:
            plan_id, created = confirm_create(user, inputs.validated_data["request_id"])
            row = plan_row(user, plan_id, timezone.localdate(timezone=SHANGHAI))
            return Response(SIPPlanSerializer(row).data, status=201 if created else 200)


@extend_schema(parameters=[EXPECTED_USER_HEADER])
class SIPPlanUpdateView(APIView):
    """Change future plan terms while preserving its identity and existing deductions."""

    @extend_schema(
        request=SIPUpdateSerializer,
        parameters=[OpenApiParameter("X-SIP-Plan-Version", str, OpenApiParameter.HEADER)],
        responses={200: SIPPlanSerializer},
    )
    def patch(self, request: Request, pk: int) -> Response:
        """Validate partial terms against the locked plan used for the change."""
        with locked_book(current_user(request).pk) as user:
            plan = plan_for_update(user, pk)
            reviewed = None
            if "X-SIP-Plan-Version" in request.headers:
                reviewed = serializers.DateTimeField().run_validation(
                    request.headers["X-SIP-Plan-Version"]
                )
            today = timezone.localdate(timezone=SHANGHAI)
            data = request.data
            target = (
                data["status"] if isinstance(data, Mapping) and data.keys() == {"status"} else None
            )
            if should_update_plan(plan, reviewed, requested_status=target):
                inputs = SIPUpdateSerializer(plan, data=data, partial=True)
                inputs.is_valid(raise_exception=True)
                update_plan(plan, inputs.validated_data, today)
            return Response(SIPPlanSerializer(plan_row(user, pk, today)).data)
