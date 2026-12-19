"""Price history and manual price maintenance."""

from django.db import DataError
from django.http import Http404
from drf_spectacular.utils import OpenApiParameter, extend_schema, extend_schema_view
from rest_framework import status
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.views import APIView

from core.api import EXPECTED_USER_HEADER
from market_data.api import get_asset
from market_data.models import AssetPrice
from market_data.serializers.assets import (
    AssetPriceDatesSerializer,
    AssetPriceKeySerializer,
    AssetPriceRangeSerializer,
    AssetPriceWriteSerializer,
    PricePointSerializer,
    PriceSerializer,
)
from market_data.services.quotes import AutomaticPriceError, delete_manual_price, store_quotes


@extend_schema(parameters=[EXPECTED_USER_HEADER])
class AssetPriceListView(APIView):
    """All three series for managing observations outside the detail window."""

    @extend_schema(
        parameters=[OpenApiParameter("code", str, required=True), AssetPriceDatesSerializer],
        responses=PriceSerializer(many=True),
    )
    def get(self, request: Request, code: str | None = None) -> Response:
        """Return only public prices, including historical IOPV."""
        asset = get_asset(request, code)
        interval = AssetPriceDatesSerializer(data=request.query_params.dict())
        interval.is_valid(raise_exception=True)
        params = interval.validated_data
        prices = asset.prices.filter(date__range=(params["from"], params["to"])).order_by(
            "-date", "kind"
        )
        return Response(PriceSerializer(prices, many=True).data)


@extend_schema(parameters=[EXPECTED_USER_HEADER])
class AssetPriceRangeView(APIView):
    """Read or maintain observations without disclosing individual portfolios."""

    @extend_schema(
        parameters=[AssetPriceRangeSerializer], responses=PricePointSerializer(many=True)
    )
    def get(self, request: Request, code: str | None = None) -> Response:
        """Select one public series without exposing any owner's holdings."""
        asset = get_asset(request, code)
        # DRF treats a blank HTML choice as omitted. Only an absent kind defaults to NAV.
        interval = AssetPriceRangeSerializer(data=request.query_params.dict())
        interval.is_valid(raise_exception=True)
        params = interval.validated_data
        prices = asset.prices.filter(
            kind=params["kind"], date__range=(params["from"], params["to"])
        ).order_by("date")
        # The chart only needs three columns. Stored prices already have four decimal places.
        points = prices.values_list("date", "price", "source")
        return Response(
            [
                {"date": day.isoformat(), "price": f"{price:.4f}", "source": source}
                for day, price, source in points
            ]
        )

    @extend_schema(request=AssetPriceWriteSerializer, responses=PriceSerializer)
    def post(self, request: Request, code: str | None = None) -> Response:
        """Source and provider are controlled by the server."""
        asset = get_asset(request, code)
        fields = AssetPriceWriteSerializer(data=request.data)
        fields.is_valid(raise_exception=True)
        price = AssetPrice(asset=asset, source=AssetPrice.Source.MANUAL, **fields.validated_data)
        try:
            store_quotes(prices=[price])
        except (DataError, ArithmeticError):
            return Response({"detail": "价格回补超出可计算或存储范围"}, status=400)
        return Response(PriceSerializer(price).data)

    @extend_schema(parameters=[AssetPriceKeySerializer], responses={204: None})
    def delete(self, request: Request, code: str | None = None) -> Response:
        """Check provenance inside the same quote lock as settlement and sync."""
        asset = get_asset(request, code)
        key = AssetPriceKeySerializer(data=request.query_params.dict())
        key.is_valid(raise_exception=True)
        try:
            delete_manual_price(asset=asset, **key.validated_data)
        except AssetPrice.DoesNotExist as exc:
            raise Http404 from exc
        except AutomaticPriceError:
            return Response({"detail": "自动同步的价格不可删除"}, status=status.HTTP_409_CONFLICT)
        except (DataError, ArithmeticError):
            return Response({"detail": "价格回补超出可计算或存储范围"}, status=400)
        return Response(status=status.HTTP_204_NO_CONTENT)


@extend_schema_view(
    get=extend_schema(parameters=[OpenApiParameter("code", str, required=True)]),
    post=extend_schema(parameters=[OpenApiParameter("code", str, required=True)]),
    delete=extend_schema(parameters=[OpenApiParameter("code", str, required=True)]),
)
class AssetPriceRangeByCodeView(AssetPriceRangeView):
    """Manage prices for exact catalog codes that cannot safely travel as URL path segments."""
