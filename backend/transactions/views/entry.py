"""Rate suggestions when entering a new holding."""

from drf_spectacular.utils import extend_schema
from rest_framework import permissions
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.views import APIView

from core.api import EXPECTED_USER_HEADER, SameSessionUser
from market_data.models.fx import rate_on
from transactions.serializers.entry import RateQuery, RateSuggestion


@extend_schema(parameters=[EXPECTED_USER_HEADER])
class EntryRateView(APIView):
    """Look up a rate even when a first holding has no position valuation yet."""

    permission_classes = [permissions.IsAuthenticated, SameSessionUser]

    @extend_schema(parameters=[RateQuery], responses=RateSuggestion)
    def get(self, request: Request) -> Response:
        """Use the most recent asset-currency to CNY rate through the chosen date."""
        form = RateQuery(data=request.query_params)
        form.is_valid(raise_exception=True)
        data = form.validated_data
        rate = rate_on(data["currency"], data["trade_date"])
        return Response(RateSuggestion({"fx_rate": rate}).data)
