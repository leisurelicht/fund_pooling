"""结合共享资产和个人持仓展示资产详情。"""

from datetime import timedelta

from django.utils import timezone
from drf_spectacular.utils import OpenApiParameter, extend_schema, extend_schema_view
from rest_framework import permissions
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.views import APIView

from core.api import current_user
from market_data.api import get_asset
from market_data.calendar import SHANGHAI
from market_data.models import AssetPrice
from market_data.serializers.assets import AssetSerializer
from portfolio.domain.ledger import load_ledger
from portfolio.domain.position import calculate_positions, percentage
from portfolio.domain.returns import ledger_return
from portfolio.serializers.asset_detail import AssetDetailSerializer
from portfolio.transactions.queries import transaction_rows


class AssetDetailView(APIView):
    """Return the public asset and the authenticated user's holdings and cash flows."""

    permission_classes = [permissions.IsAuthenticated]

    @extend_schema(responses=AssetDetailSerializer)
    def get(self, request: Request, code: str | None = None) -> Response:
        """Compute the return using only this asset's positions and payments in transit."""
        asset = get_asset(request, code)
        user = current_user(request)
        as_of = timezone.now()
        day = timezone.localdate(as_of, timezone=SHANGHAI)
        ledger = load_ledger(user, day, asset=asset)
        rows, totals = calculate_positions(user, day, ledger=ledger, as_of=as_of)
        # The visible rows exclude closed channels. Their invested costs and realized
        # gains still contribute to asset-wide returns through the ledger totals.
        valued = any(row.market_value is not None for row in rows)
        complete = not (totals.missing_price or totals.missing_fx)
        prices: dict[str, list[AssetPrice]] = {kind: [] for kind in AssetPrice.Kind.values}
        for price in asset.prices.filter(date__range=(day - timedelta(days=29), day)).order_by(
            "-date"
        ):
            prices[price.kind].append(price)
        data = {
            **AssetSerializer(asset).data,
            "prices": prices,
            "holdings": rows or None,
            "totals": {
                "shares": sum(row.shares for row in rows),
                "remaining_cost": totals.remaining_cost if valued else None,
                "market_value": totals.market_value if valued else None,
                "holding_gain": totals.holding_gain if valued else None,
                "holding_gain_pct": totals.holding_gain_pct,
                "total_gain": totals.holding_gain + totals.realized_gain if complete else None,
                "cumulative_gain_pct": percentage(totals.gain_since_open, totals.invested_cost)
                if complete
                else None,
                "missing_price": totals.missing_price,
                "missing_fx": totals.missing_fx,
            }
            if rows
            else None,
            "recent_transactions": transaction_rows(user, asset=asset)[:10],
            "annualized_return": ledger_return(ledger, rows),
        }
        return Response(AssetDetailSerializer(data).data)


@extend_schema_view(get=extend_schema(parameters=[OpenApiParameter("code", str, required=True)]))
class AssetDetailByCodeView(AssetDetailView):
    """Look up the exact code as query data when a browser would normalize its path."""
