"""交易流水后台管理。"""

from collections.abc import Iterable
from datetime import date
from typing import Any

from django.contrib import admin
from django.core.exceptions import PermissionDenied
from django.db import models
from django.http import HttpRequest

from accounts.locks import locked_book_selection
from core.admin import VersionedAdmin
from core.errors import BusinessError, InvalidInputError
from transactions.domain.ledger import first_posting_date
from transactions.domain.ledger_writes import notify_ledger_change
from transactions.models import Transaction
from transactions.serializers.entry import TradeFields
from transactions.services.correction import (
    EDITABLE_FIELDS,
    correct_order,
    delete_order,
    editable_order,
    require_unfilled,
)
from transactions.services.locking import locked_order


def _notify_changes(orders: Iterable[Transaction]) -> None:
    starts: dict[int, date] = {}
    for order in orders:
        if order.status != Transaction.Status.VOIDED and (day := first_posting_date(order)):
            starts[order.user_id] = min(starts.get(order.user_id, day), day)
    for user_id, day in starts.items():
        notify_ledger_change(user_id, day)


@admin.register(Transaction)
class TransactionAdmin(VersionedAdmin):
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
    list_select_related = ("user", "asset")
    date_hierarchy = "trade_date"
    ordering = ("-trade_date", "-created_at")
    list_per_page = 50

    def has_add_permission(self, request: HttpRequest) -> bool:
        """交易由 API 创建，后台不提供手工录入。"""
        return False

    def get_readonly_fields(
        self, request: HttpRequest, obj: Transaction | None = None
    ) -> tuple[str, ...]:
        """后台只允许备注和未成交申请的更正，不能直接改写确认、关联或回单字段。"""
        editable = {"notes"}
        if obj and obj.status == Transaction.Status.PENDING and not obj.receipts.exists():
            editable.update({"amount"} if obj.source == Transaction.Source.SIP else EDITABLE_FIELDS)
        return tuple(f.name for f in Transaction._meta.fields if f.name not in editable)

    def has_delete_permission(self, request: HttpRequest, obj: Transaction | None = None) -> bool:
        """只有未成交的手工申请可删除，定投和已入账的交易须走撤销流程。"""
        if obj and (
            obj.status != Transaction.Status.PENDING
            or obj.source != Transaction.Source.MANUAL
            or obj.receipts.exists()
        ):
            return False
        return super().has_delete_permission(request, obj)

    def save_model(self, request: HttpRequest, obj: Transaction, form: Any, change: bool) -> None:
        """按账本、计划、交易的顺序锁定最新版本，复用申请更正和重算通知。"""
        with locked_order(obj.user_id, obj.pk) as (order, _):
            self.check_revision(order.updated_at, obj.updated_at)
            facts = {key: getattr(obj, key) for key in form.changed_data if key != "notes"}
            if facts:
                require_unfilled(order, deleting=False)
                fields = TradeFields(data=facts, partial=True)
                if not fields.is_valid():
                    raise InvalidInputError({k: str(v[0]) for k, v in fields.errors.items()})
                correct_order(order, fields.validated_data, obj.updated_at)
            if "notes" in form.changed_data:
                order.notes = obj.notes
                order.save(update_fields=["notes", "updated_at"])
            obj.updated_at = order.updated_at

    def delete_model(self, request: HttpRequest, obj: Transaction) -> None:
        """Recheck eligibility and version after locking, including a concurrent fill."""
        try:
            with editable_order(obj.user_id, obj.pk, deleting=True) as order:
                delete_order(order, obj.updated_at)
        except BusinessError as exc:
            raise PermissionDenied(str(exc)) from exc

    def delete_queryset(self, request: HttpRequest, queryset: models.QuerySet[Transaction]) -> None:
        """Lock in primary key order and reject the whole selection if any row was filled."""
        with locked_book_selection(queryset) as (selected, _):
            orders = (
                selected.select_for_update(of=("self",)).order_by("pk").prefetch_related("receipts")
            )
            for order in orders:
                try:
                    require_unfilled(order, deleting=True)
                except BusinessError as exc:
                    raise PermissionDenied(str(exc)) from exc
            _notify_changes(orders)
            super().delete_queryset(request, selected)
