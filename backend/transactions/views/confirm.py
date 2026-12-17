"""Preview a confirmation date and register the platform's actual outcome."""

from django.shortcuts import get_object_or_404
from drf_spectacular.utils import extend_schema
from rest_framework import permissions
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.views import APIView

from core.api import EXPECTED_USER_HEADER, SameSessionUser, current_user
from transactions.domain.applications import expected_confirm_date
from transactions.models import Transaction
from transactions.serializers.confirmation import (
    EffectiveDateSerializer,
    ExpectedDateSerializer,
    OutcomeSerializer,
)
from transactions.serializers.receipts import ConfirmationRow
from transactions.services.confirmation import confirm_order, require_confirmable
from transactions.services.locking import locked_order


@extend_schema(parameters=[EXPECTED_USER_HEADER])
class TransactionConfirmView(APIView):
    """Record the platform outcome, or preview an estimate from a proposed application date."""

    permission_classes = [permissions.IsAuthenticated, SameSessionUser]

    @extend_schema(parameters=[EffectiveDateSerializer], responses=ExpectedDateSerializer)
    def get(self, request: Request, pk: int) -> Response:
        """Use the same product calendar as the SIP reminder without changing the application."""
        order = get_object_or_404(Transaction, pk=pk, user=request.user, type="buy", venue="otc")
        form = EffectiveDateSerializer(data=request.query_params)
        form.is_valid(raise_exception=True)
        estimate = expected_confirm_date(
            order.asset, form.validated_data["effective_application_date"]
        )
        return Response({"expected_confirm_date": estimate})

    @extend_schema(request=OutcomeSerializer, responses=ConfirmationRow)
    def post(self, request: Request, pk: int) -> Response:
        """Validate the outcome against the locked application and return its receipt."""
        with locked_order(current_user(request).pk, pk) as (order, plan):
            require_confirmable(order)
            form = OutcomeSerializer(data=request.data, context={"order": order})
            form.is_valid(raise_exception=True)
            result, since = confirm_order(order, plan, form.validated_data)
            return Response(ConfirmationRow(result, context={"since": since}).data)
