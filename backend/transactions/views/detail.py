"""Read one ledger entry and correct or remove an unfilled application."""

from datetime import datetime

from django.shortcuts import get_object_or_404
from drf_spectacular.utils import OpenApiParameter, extend_schema
from rest_framework import permissions, serializers
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.views import APIView

from core.api import EXPECTED_USER_HEADER, SameSessionUser, current_user
from transactions.models import Transaction
from transactions.serializers.detail import TransactionDetail
from transactions.serializers.entry import TradeFields
from transactions.serializers.receipts import DeletedTransactionSerializer
from transactions.services.correction import correct_order, delete_order, editable_order

REVIEWED_VERSION = OpenApiParameter(
    "X-Transaction-Version",
    location=OpenApiParameter.HEADER,
    description="打开修改或删除窗口时的版本",
)


def reviewed_version(request: Request) -> datetime | None:
    """Read the optional version from the edit or deletion dialog."""
    if version := request.headers.get(REVIEWED_VERSION.name):
        return serializers.DateTimeField().run_validation(version)
    return None


@extend_schema(parameters=[EXPECTED_USER_HEADER])
class TransactionDetailView(APIView):
    """Apply edits and deletions to the same owned row used for receipt and history detail."""

    permission_classes = [permissions.IsAuthenticated, SameSessionUser]

    @extend_schema(responses=TransactionDetail)
    def get(self, request: Request, pk: int) -> Response:
        """Show the original entry, current outcomes, counterpart and correction history."""
        order = get_object_or_404(Transaction, pk=pk, user=request.user)
        return Response(TransactionDetail(order).data)

    @extend_schema(parameters=[REVIEWED_VERSION], request=TradeFields, responses=TransactionDetail)
    def patch(self, request: Request, pk: int) -> Response:
        """Validate a partial correction and include its snapshot impact."""
        with editable_order(current_user(request).pk, pk, deleting=False) as order:
            form = TradeFields(data=request.data, partial=True)
            form.is_valid(raise_exception=True)
            since = correct_order(order, form.validated_data, reviewed_version(request))
            return Response(TransactionDetail(order, context={"since": since}).data)

    @extend_schema(
        parameters=[
            REVIEWED_VERSION,
            OpenApiParameter(
                "Prefer", location=OpenApiParameter.HEADER, enum=["return=representation"]
            ),
        ],
        request=None,
        responses={204: None, 200: DeletedTransactionSerializer},
    )
    def delete(self, request: Request, pk: int) -> Response:
        """Remove one application and optionally return a recalculation receipt."""
        with editable_order(current_user(request).pk, pk, deleting=True) as order:
            since = delete_order(order, reviewed_version(request))
            preferences = request.headers.get("Prefer", "").lower().split(",")
            if "return=representation" not in (value.strip() for value in preferences):
                return Response(status=204)
            receipt = DeletedTransactionSerializer.for_order(pk, order, since)
            return Response(receipt.data, headers={"Preference-Applied": "return=representation"})
