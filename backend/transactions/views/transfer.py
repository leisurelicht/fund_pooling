"""Register a paired transfer between holdings."""

from drf_spectacular.utils import extend_schema
from rest_framework import permissions
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.views import APIView

from accounts.locks import locked_book
from core.api import EXPECTED_USER_HEADER, SameSessionUser, current_user
from transactions.serializers.receipts import EntryResultSerializer
from transactions.serializers.transfer import TransferIdentity, TransferInput
from transactions.services.transfer import existing_pair, write_pair


@extend_schema(parameters=[EXPECTED_USER_HEADER])
class TransferCreateView(APIView):
    """Create or replay one pair in outgoing, incoming order."""

    permission_classes = [permissions.IsAuthenticated, SameSessionUser]

    @extend_schema(
        request=TransferInput,
        responses={200: EntryResultSerializer(many=True), 201: EntryResultSerializer(many=True)},
    )
    def post(self, request: Request) -> Response:
        """Serialize both legs with every other ledger mutation for this owner."""
        identity = TransferIdentity(data=request.data)
        identity.is_valid(raise_exception=True)
        with locked_book(current_user(request).pk) as user:
            pair = existing_pair(user, identity.validated_data.get("client_request_id"))
            if pair:
                return Response(EntryResultSerializer(pair, many=True).data)
            form = TransferInput(data=request.data)
            form.is_valid(raise_exception=True)
            pair = write_pair(user, form.validated_data)
            return Response(EntryResultSerializer(pair, many=True).data, status=201)
