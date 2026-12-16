"""SIPPlan 后台管理。"""

from django.contrib import admin
from django.http import HttpRequest

from sips.models import SIPPlan


@admin.register(SIPPlan)
class SIPPlanAdmin(admin.ModelAdmin):  # type: ignore[type-arg]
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
    autocomplete_fields = ("user", "asset", "channel")
    list_select_related = ("user", "asset", "channel__user", "channel__preset")
    ordering = ("-created_at",)
    list_per_page = 50

    def get_readonly_fields(
        self, request: HttpRequest, obj: SIPPlan | None = None
    ) -> tuple[str, ...]:
        """定投开始后保留原账本和渠道归属。"""
        return ("user", "channel") if obj else ()
