"""List and create ledger transactions at the collection endpoint."""

from typing import Any

from django.db import models
from drf_spectacular.utils import extend_schema
from rest_framework import generics
from rest_framework.request import Request
from rest_framework.response import Response

from core.api import StandardPagination, current_user
from portfolio.models import Transaction
from portfolio.transactions.entry import TransactionCreateView
from portfolio.transactions.queries import (
    TransactionFilters,
    TransactionListRowSerializer,
    transaction_rows,
)


class TransactionPagination(StandardPagination):
    """Show five pending applications by default while keeping ordinary ledger pages intact."""

    page_size_query_description = "每页条数，待确认默认 5 条，其他查询默认 20 条，上限 100 条。"

    def get_page_size(self, request: Request) -> int | None:
        """Explicit sizes use the shared ledger limit, including on filtered pending pages."""
        self.page_size = (
            5
            if request.query_params.get("status") == Transaction.Status.PENDING
            else StandardPagination.page_size
        )
        return super().get_page_size(request)


class TransactionListView(TransactionCreateView, generics.ListAPIView[Transaction]):
    """Browse the current owner's ledger or post one new entry on the same collection."""

    serializer_class = TransactionListRowSerializer
    pagination_class = TransactionPagination

    @extend_schema(
        parameters=[TransactionFilters], responses=TransactionListRowSerializer(many=True)
    )
    def get(self, request: Request, *args: Any, **kwargs: Any) -> Response:
        """Return standard DRF pagination for all statuses, including failed and voided."""
        return self.list(request, *args, **kwargs)

    def get_queryset(self) -> models.QuerySet[Transaction]:
        """Apply validated filters before counting and fetching the current page."""
        form = TransactionFilters(data=self.request.query_params)
        form.is_valid(raise_exception=True)
        params: dict[str, Any] = dict(form.validated_data)
        return transaction_rows(current_user(self.request), **params)
