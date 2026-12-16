"""交易流水后台管理。"""

from django.contrib import admin
from django.http import HttpRequest

from transactions.models import Transaction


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
