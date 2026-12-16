"""SIP plan listing, creation and updates."""

from collections.abc import Mapping
from typing import Any

from django.contrib.auth.models import User
from django.core.paginator import Paginator
from django.db import models, transaction
from django.shortcuts import get_object_or_404
from django.utils import timezone
from drf_spectacular.utils import OpenApiParameter, extend_schema, extend_schema_view
from rest_framework import generics, permissions, serializers, status
from rest_framework.exceptions import ValidationError
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.utils.urls import remove_query_param
from rest_framework.views import APIView

from accounts.locks import lock_user
from channels.models import UserChannel
from core.api import StandardPagination, current_user
from portfolio.api import fingerprint
from portfolio.domain import is_trading_day
from portfolio.domain.ledger_writes import LedgerConflict
from portfolio.domain.sip_quota import adopt_legacy_slots, confirmed_target_reached
from portfolio.domain.sips import PlanRow, sip_plan_rows
from portfolio.domain.valuation import SHANGHAI
from portfolio.models import Asset, SIPPlan
from portfolio.serializers import (
    SIPCreateSerializer,
    SIPPlanFilterSerializer,
    SIPPlanSerializer,
    SIPUpdateSerializer,
)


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
class SIPPlanListView(generics.ListAPIView[Any]):
    """定投计划列表，包括可补记历史扣款的已暂停和已结束计划。"""

    permission_classes = [permissions.IsAuthenticated]
    serializer_class = SIPPlanSerializer
    pagination_class = SIPPlanPagination

    def get_queryset(self) -> models.QuerySet[SIPPlan]:
        """先按当前用户、资产和渠道限制计划，再批量取得相关公告和扣款。"""
        user = current_user(self.request)
        plans = sip_plan_rows(user)
        filters = SIPPlanFilterSerializer(data=self.request.query_params)
        filters.is_valid(raise_exception=True)
        if code := filters.validated_data.get("asset_code"):
            plans = plans.filter(asset__code=code)
        if channel := filters.validated_data.get("channel_id"):
            plans = plans.filter(channel_id=channel)
        if key := filters.validated_data.get("create_request_id"):
            plans = plans.filter(create_request_id=key)
        return plans

    def list(self, request: Request, *args: Any, **kwargs: Any) -> Response:
        """对全部匹配计划按状态、实际下次扣款日和 ID 稳定排序后分页。"""
        today = timezone.localdate(timezone=SHANGHAI)
        rows = [PlanRow.from_plan(plan, today) for plan in self.get_queryset()]
        status_order = {status: i for i, status in enumerate(SIPPlan.Status.values)}
        rows.sort(
            key=lambda row: (
                status_order[row.plan.status],
                row.next_deduction_date is None,
                row.next_deduction_date,
                row.plan.pk,
            )
        )
        page = self.paginate_queryset(rows)
        response = self.get_paginated_response(self.get_serializer(page, many=True).data)
        response.data["all_ended"] = bool(rows) and all(
            row.plan.status == SIPPlan.Status.ENDED for row in rows
        )
        response.data["due_plan_count"] = sum(row.history.due_unconfirmed > 0 for row in rows)
        response.data["calendar_expired"] = is_trading_day("CN", today, with_status=True).expired
        return response

    @extend_schema(
        request=SIPCreateSerializer,
        parameters=[OpenApiParameter("Idempotency-Key", str, OpenApiParameter.HEADER)],
        responses={201: SIPPlanSerializer, 200: SIPPlanSerializer},
    )
    @transaction.atomic
    def post(self, request: Request) -> Response:
        """Create one plan per submitted intent, including when the response was lost."""
        user = lock_user(current_user(request).pk)
        inputs = SIPCreateSerializer(data=request.data)
        inputs.is_valid(raise_exception=True)
        fields = dict(inputs.validated_data)
        key = None
        signature = ""
        if "Idempotency-Key" in request.headers:
            key = serializers.UUIDField().run_validation(request.headers["Idempotency-Key"])
            signature = fingerprint(fields)
            prior = SIPPlan.objects.filter(user=user, create_request_id=key).first()
            if prior:
                if prior.create_fingerprint != signature:
                    raise LedgerConflict("该次新建请求已经保存，请重新核对计划")
                return sip_plan_response(user, prior.pk)
        asset = Asset.objects.select_for_update().filter(code=fields.pop("asset_code")).first()
        if asset is None or asset.status == Asset.Status.LIQUIDATED:
            raise ValidationError({"asset_code": "请选择尚未清盘的资产"})
        channel = UserChannel.objects.filter(
            pk=fields.pop("channel_id"), user=user, is_archived=False
        ).first()
        if channel is None:
            raise ValidationError({"channel_id": "请选择当前账本中未归档的渠道"})
        plan = SIPPlan.objects.create(
            user=user,
            asset=asset,
            channel=channel,
            create_request_id=key,
            create_fingerprint=signature,
            **fields,
        )
        return sip_plan_response(user, plan.pk, status.HTTP_201_CREATED)


def sip_plan_response(user: User, pk: int, code: int = status.HTTP_200_OK) -> Response:
    """Re-read database-tracked terms and calculate the same card as the refreshed list."""
    plan = get_object_or_404(sip_plan_rows(user), pk=pk)
    return Response(
        SIPPlanSerializer(PlanRow.from_plan(plan, timezone.localdate(timezone=SHANGHAI))).data,
        status=code,
    )


def set_sip_status(plan: SIPPlan, target: str) -> None:
    """Apply a status-only PATCH to the locked, nonterminal plan."""
    fields = ["status", "updated_at"]
    if target == SIPPlan.Status.ACTIVE:
        today = timezone.localdate(timezone=SHANGHAI)
        if plan.end_type == SIPPlan.EndType.BY_DATE and plan.end_date and plan.end_date < today:
            raise ValidationError({"detail": "已过计划截止日，无法恢复"})
        if confirmed_target_reached(plan):
            raise ValidationError({"detail": "已确认期数达到目标，无法恢复"})
        plan.last_resumed_on = today
        fields.append("last_resumed_on")
    plan.status = target
    plan.save(update_fields=fields)


class SIPPlanUpdateView(APIView):
    """Change future plan terms while preserving its identity and existing deductions."""

    permission_classes = [permissions.IsAuthenticated]

    @extend_schema(
        request=SIPUpdateSerializer,
        parameters=[OpenApiParameter("X-SIP-Plan-Version", str, OpenApiParameter.HEADER)],
        responses={200: SIPPlanSerializer},
    )
    @transaction.atomic
    def patch(self, request: Request, pk: int) -> Response:
        """Validate and apply a partial edit against the locked plan and current ledger."""
        user = lock_user(current_user(request).pk)
        plan = get_object_or_404(
            SIPPlan.objects.select_for_update(of=("self",)), pk=pk, user=user, channel__user=user
        )
        if isinstance(request.data, Mapping) and "status" in request.data:
            if plan.status == SIPPlan.Status.ENDED:
                raise ValidationError({"detail": "计划已结束，无法变更状态"})
            if request.data.keys() == {"status"} and request.data["status"] == plan.status:
                # A lost receipt may be replayed with the originally reviewed version.
                return sip_plan_response(user, pk)
        if "X-SIP-Plan-Version" in request.headers:
            reviewed = serializers.DateTimeField().run_validation(
                request.headers["X-SIP-Plan-Version"]
            )
            if reviewed != plan.updated_at:
                raise LedgerConflict("计划已更新，请重新核对当前计划")
        if plan.status == SIPPlan.Status.ENDED:
            raise ValidationError({"detail": "已结束的计划不能修改"})
        inputs = SIPUpdateSerializer(plan, data=request.data, partial=True)
        inputs.is_valid(raise_exception=True)
        if "status" in inputs.validated_data:
            set_sip_status(plan, inputs.validated_data["status"])
            return sip_plan_response(user, pk)
        changes = {k: v for k, v in inputs.validated_data.items() if getattr(plan, k) != v}
        if changes:
            target_changed = bool({"end_type", "end_count"} & changes.keys())
            if target_changed:
                adopt_legacy_slots(plan)
            for field, value in changes.items():
                setattr(plan, field, value)
            if target_changed and confirmed_target_reached(plan):
                plan.status = SIPPlan.Status.ENDED
                changes["status"] = plan.status
            plan.save(update_fields=[*changes, "updated_at"])
        return sip_plan_response(user, pk)
