"""DailySnapshot 后台管理。"""

from django.contrib import admin
from django.http import HttpRequest

from snapshots.models import DailySnapshot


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
