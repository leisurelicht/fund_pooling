"""行情同步状态后台。"""

from django.contrib import admin

from core.admin import ReadOnlyAdmin
from quote_sync.models import QuoteSyncState


@admin.register(QuoteSyncState)
class QuoteSyncStateAdmin(ReadOnlyAdmin):
    """只读查看任务维护的最近结果。"""

    list_display = ("user", "price_synced_at", "fx_synced_at", "updated_at")
    search_fields = ("user__username",)
    list_select_related = ("user",)
