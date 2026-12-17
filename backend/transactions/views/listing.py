"""List and create ledger transactions at the collection endpoint."""

from typing import Any

from django.db import models
from drf_spectacular.utils import extend_schema
from rest_framework import generics, permissions
from rest_framework.request import Request
from rest_framework.response import Response

from accounts.locks import locked_book
from core.api import EXPECTED_USER_HEADER, SameSessionUser, StandardPagination, current_user
from transactions.models import Transaction
from transactions.queries import transaction_rows
from transactions.serializers.entry import EntryIdentity, EntrySerializer
from transactions.serializers.listing import TransactionFilters, TransactionListRowSerializer
from transactions.serializers.receipts import EntryResultSerializer
from transactions.services.entry import create_entry, existing_entry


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


@extend_schema(parameters=[EXPECTED_USER_HEADER])
class TransactionListView(generics.ListAPIView[Transaction]):
    """Browse the current owner's ledger or post one new entry on the same collection."""

    permission_classes = [permissions.IsAuthenticated, SameSessionUser]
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

    @extend_schema(
        request=EntrySerializer, responses={200: EntryResultSerializer, 201: EntryResultSerializer}
    )
    def post(self, request: Request) -> Response:
        """Replay a successful submission or validate the full entry within the same lock."""
        identity = EntryIdentity(data=request.data)
        identity.is_valid(raise_exception=True)
        key = identity.validated_data.get("client_request_id")
        with locked_book(current_user(request).pk) as user:
            prior = existing_entry(user, identity.validated_data["type"], key)
            if prior:
                return Response(EntryResultSerializer(prior).data)
            form = EntrySerializer(data=request.data)
            form.is_valid(raise_exception=True)
            order = create_entry(user, form.validated_data)
            return Response(EntryResultSerializer(order).data, status=201)
