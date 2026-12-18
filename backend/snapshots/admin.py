"""DailySnapshot 后台管理。"""

from django.contrib import admin

from core.admin import ReadOnlyAdmin
from snapshots.models import DailySnapshot


@admin.register(DailySnapshot)
class DailySnapshotAdmin(ReadOnlyAdmin):
    """每日资产定格（只读，由结算命令写入）。"""

    list_display = ("user", "date", "pending_close", "total_market_value", "daily_gain")
    list_filter = ("date",)
    search_fields = ("user__username",)
    list_select_related = ("user",)
    date_hierarchy = "date"
    ordering = ("-date",)
    list_per_page = 50
