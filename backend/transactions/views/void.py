"""Void ledger entries or resolve an original SIP debit against its replacement."""

from drf_spectacular.utils import PolymorphicProxySerializer, extend_schema
from rest_framework import permissions
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.views import APIView

from core.api import EXPECTED_USER_HEADER, SameSessionUser, current_user
from sips.services.reconciliation import Review, restoration_plan
from transactions.serializers.receipts import ConfirmationRow, reconciliation_receipt
from transactions.serializers.reversal import RestoreConflict, RestoreInput, VoidInput
from transactions.services.locking import locked_book_and_plan
from transactions.services.reversal import restore_deduction, void_orders


@extend_schema(parameters=[EXPECTED_USER_HEADER])
class TransactionVoidView(APIView):
    """Void one transaction or both legs in ledger lock order."""

    permission_classes = [permissions.IsAuthenticated, SameSessionUser]

    @extend_schema(
        request=VoidInput,
        responses=PolymorphicProxySerializer(
            component_name="VoidResult",
            serializers=[ConfirmationRow, ConfirmationRow(many=True)],
            resource_type_field_name=None,
            many=False,
        ),
    )
    def post(self, request: Request, pk: int) -> Response:
        """Return one revised row or both legs of a transfer."""
        with locked_book_and_plan(current_user(request).pk, pk) as (ref, _):
            form = VoidInput(data=request.data)
            form.is_valid(raise_exception=True)
            orders, since = void_orders(ref, form.validated_data.get("version"))
            result = ConfirmationRow(orders, many=True, context={"since": since}).data
            return Response(result if ref.transfer_group else result[0])


@extend_schema(parameters=[EXPECTED_USER_HEADER])
class TransactionRestoreView(APIView):
    """Restore a verified original deduction or submit a versioned two-row reconciliation."""

    permission_classes = [permissions.IsAuthenticated, SameSessionUser]

    @extend_schema(request=RestoreInput, responses={200: ConfirmationRow, 409: RestoreConflict})
    def post(self, request: Request, pk: int) -> Response:
        """Freeze the same receipt that will be returned on a keyed retry."""
        with locked_book_and_plan(current_user(request).pk, pk) as (ref, linked_plan):
            plan = restoration_plan(ref, linked_plan)
            form = RestoreInput(data=request.data)
            form.is_valid(raise_exception=True)
            result = restore_deduction(
                ref, plan, form.validated_data, build_receipt=reconciliation_receipt
            )
            if isinstance(result, Review):
                return Response(RestoreConflict(result).data, status=409)
            return Response(result)
