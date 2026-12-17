"""交易流水后台管理。"""

from collections.abc import Iterable
from datetime import date
from typing import Any

from django.contrib import admin
from django.db import models
from django.http import HttpRequest
from django.shortcuts import get_object_or_404

from accounts.locks import locked_book, locked_book_selection
from transactions.domain.ledger import first_posting_date
from transactions.domain.ledger_writes import notify_ledger_change
from transactions.models import Transaction


def _notify_changes(orders: Iterable[Transaction]) -> None:
    starts: dict[int, date] = {}
    for order in orders:
        if order.status != Transaction.Status.VOIDED and (day := first_posting_date(order)):
            starts[order.user_id] = min(starts.get(order.user_id, day), day)
    for user_id, day in starts.items():
        notify_ledger_change(user_id, day)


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

    def save_model(self, request: HttpRequest, obj: Transaction, form: Any, change: bool) -> None:
        """Account for both the old and new posting dates when an operator corrects a row."""
        with locked_book(obj.user_id) as owner:
            original = get_object_or_404(Transaction, user=owner, pk=obj.pk)
            super().save_model(request, obj, form, change)
            if set(form.changed_data) - {"notes"}:
                _notify_changes((original, obj))

    def delete_model(self, request: HttpRequest, obj: Transaction) -> None:
        """Use the same locked deletion path for single and multiple entries."""
        self.delete_queryset(request, Transaction.objects.filter(pk=obj.pk))

    def delete_queryset(self, request: HttpRequest, queryset: models.QuerySet[Transaction]) -> None:
        """Collect effective dates before cascades remove dated redemption receipts."""
        with locked_book_selection(queryset) as (selected, _):
            _notify_changes(selected.prefetch_related("receipts"))
            super().delete_queryset(request, selected)
