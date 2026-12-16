"""个人账本后台。"""

from django.contrib import admin
from django.http import HttpRequest

from portfolio.models import QuoteSyncState, Transaction


@admin.register(QuoteSyncState)
class QuoteSyncStateAdmin(admin.ModelAdmin):  # type: ignore[type-arg]
    """只读查看任务维护的最近结果。"""

    list_display = ("user", "price_synced_at", "fx_synced_at", "updated_at")
    search_fields = ("user__username",)
    list_select_related = ("user",)

    def has_add_permission(self, request: HttpRequest) -> bool:
        """同步任务负责创建记录。"""
        return False

    def has_change_permission(
        self, request: HttpRequest, obj: QuoteSyncState | None = None
    ) -> bool:
        """同步状态仅由实际任务更新。"""
        return False

    def has_delete_permission(
        self, request: HttpRequest, obj: QuoteSyncState | None = None
    ) -> bool:
        """任务结果通过清空账本移除。"""
        return False
