"""结合共享资产和个人持仓展示资产详情。"""

from django.utils import timezone
from drf_spectacular.utils import OpenApiParameter, extend_schema, extend_schema_view
from rest_framework import permissions
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.views import APIView

from core.api import EXPECTED_USER_HEADER, SameSessionUser, current_user
from market_data.api import get_asset
from portfolio.serializers.asset_detail import AssetDetailSerializer
from portfolio.services.assets import asset_detail


@extend_schema(parameters=[EXPECTED_USER_HEADER])
class AssetDetailView(APIView):
    """Return the public asset and the authenticated user's holdings and cash flows."""

    permission_classes = [permissions.IsAuthenticated, SameSessionUser]

    @extend_schema(responses=AssetDetailSerializer)
    def get(self, request: Request, code: str | None = None) -> Response:
        """Compute the return using only this asset's positions and payments in transit."""
        data = asset_detail(current_user(request), get_asset(request, code), timezone.now())
        return Response(AssetDetailSerializer(data).data)


@extend_schema_view(get=extend_schema(parameters=[OpenApiParameter("code", str, required=True)]))
class AssetDetailByCodeView(AssetDetailView):
    """Look up the exact code as query data when a browser would normalize its path."""
