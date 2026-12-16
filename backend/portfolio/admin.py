"""个人账本后台。"""

from django.contrib import admin
from django.http import HttpRequest

from portfolio.models import DailySnapshot, SIPPlan, Transaction, UserSettings


@admin.register(Transaction)
class TransactionAdmin(admin.ModelAdmin):  # type: ignore[type-arg]
    """交易流水。"""

    list_display = (
        "id",
        "user",
        "asset",
        "type",
        "venue",
        "trade_date",
        "amount",
        "status",
        "source",
    )
    list_filter = ("type", "venue", "status", "source", "trade_date")
    search_fields = ("user__username", "asset__code", "asset__name", "notes")
    readonly_fields = ("user", "channel")
    autocomplete_fields = ("asset",)
    date_hierarchy = "trade_date"
    ordering = ("-trade_date", "-created_at")
    list_per_page = 50

    def has_add_permission(self, request: HttpRequest) -> bool:
        """交易由 API 创建，后台不提供手工录入。"""
        return False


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


@admin.register(DailySnapshot)
class DailySnapshotAdmin(admin.ModelAdmin):  # type: ignore[type-arg]
    """每日资产定格（只读，由结算命令写入）。"""

    list_display = ("user", "date", "pending_close", "total_market_value", "daily_gain")
    list_filter = ("date",)
    search_fields = ("user__username",)
    autocomplete_fields = ("user",)
    date_hierarchy = "date"
    ordering = ("-date",)
    list_per_page = 50

    def has_add_permission(self, request: HttpRequest) -> bool:
        """每日资产定格由结算命令写入，不提供后台新增。"""
        return False


@admin.register(UserSettings)
class UserSettingsAdmin(admin.ModelAdmin):  # type: ignore[type-arg]
    """用户同步开关。"""

    list_display = (
        "user",
        "price_sync_enabled",
        "fx_sync_enabled",
        "price_synced_at",
        "fx_synced_at",
    )
    search_fields = ("user__username",)
    autocomplete_fields = ("user",)
