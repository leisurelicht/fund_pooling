"""SIPPlan 后台管理。"""

from typing import Any

from django.contrib import admin
from django.http import HttpRequest
from django.utils import timezone

from accounts.locks import locked_book
from core.admin import VersionedAdmin
from market_data.calendar import SHANGHAI
from sips.models import SIPPlan
from sips.services.plans import plan_for_update, should_update_plan, update_plan


@admin.register(SIPPlan)
class SIPPlanAdmin(VersionedAdmin):
    """定投计划。"""

    list_display = (
        "id",
        "user",
        "asset",
        "channel",
        "amount",
        "frequency",
        "deduction_day",
        "on_non_trading",
        "start_date",
        "status",
    )
    list_filter = ("frequency", "on_non_trading", "status")
    search_fields = ("user__username", "asset__code", "asset__name")
    readonly_fields = ("user", "asset", "channel", "start_date", "status", "last_resumed_on")
    list_select_related = ("user", "asset", "channel__user", "channel__preset")
    ordering = ("-created_at",)
    list_per_page = 50

    def has_add_permission(self, request: HttpRequest) -> bool:
        """新建计划须经过登记和确认。"""
        return False

    def has_delete_permission(self, request: HttpRequest, obj: SIPPlan | None = None) -> bool:
        """保留计划、排期版本和实扣的关联。"""
        return False

    def has_change_permission(self, request: HttpRequest, obj: SIPPlan | None = None) -> bool:
        """已结束计划仅供查看。"""
        return (
            obj is None or obj.status != SIPPlan.Status.ENDED
        ) and super().has_change_permission(request, obj)

    def save_model(self, request: HttpRequest, obj: SIPPlan, form: Any, change: bool) -> None:
        """在账本和计划锁内复查版本，只修改未来条款并重新核对完成期数。"""
        with locked_book(obj.user_id) as user:
            plan = plan_for_update(user, obj.pk)
            if should_update_plan(plan, obj.updated_at, requested_status=None):
                changes = {field: getattr(obj, field) for field in form.changed_data}
                update_plan(plan, changes, timezone.localdate(timezone=SHANGHAI))
