"""Asset catalog, asset detail and manual quote sync."""

from datetime import timedelta
from typing import Any

from django.db import DataError, models
from django.http import Http404
from django.shortcuts import get_object_or_404
from django.utils import timezone
from drf_spectacular.utils import OpenApiParameter, extend_schema, extend_schema_view
from rest_framework import generics, permissions, status
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.views import APIView

from portfolio.api import current_user
from portfolio.domain.ledger import load_ledger
from portfolio.domain.position import calculate_positions, percentage
from portfolio.domain.returns import ledger_return
from portfolio.domain.snapshots import AutomaticPriceError, delete_manual_price, store_quotes
from portfolio.domain.valuation import SHANGHAI
from portfolio.models import Asset, AssetPrice
from portfolio.quotes.sync import sync_quotes
from portfolio.serializers import AssetSerializer, SyncPricesResponseSerializer
from portfolio.serializers.asset_detail import AssetDetailSerializer
from portfolio.serializers.assets import (
    AssetPriceDatesSerializer,
    AssetPriceKeySerializer,
    AssetPriceRangeSerializer,
    AssetPriceWriteSerializer,
    PricePointSerializer,
    PriceSerializer,
)
from portfolio.transactions.queries import transaction_rows


class AssetListCreateView(generics.ListCreateAPIView[Asset]):
    """资产搜索与新建。

    GET  /api/portfolio/assets/?q=     模糊匹配 code 与 name，分页
    POST /api/portfolio/assets/        手工新建资产
    """

    serializer_class = AssetSerializer
    permission_classes = [permissions.IsAuthenticated]

    def get_queryset(self) -> models.QuerySet[Asset, Asset]:
        """精确代码排在所有模糊结果之前，其余结果按代码稳定分页。"""
        qs = Asset.objects.all()
        q = self.request.query_params.get("q", "").strip()
        if q:
            matches = qs.filter(models.Q(code__icontains=q) | models.Q(name__icontains=q))
            return matches.order_by(models.Case(models.When(code=q, then=0), default=1), "code")
        return qs.order_by("code")

    def create(self, request: Request, *args: Any, **kwargs: Any) -> Response:
        """手工新建资产，code 重复返回 409。"""
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        fields = dict(serializer.validated_data)
        code = fields.pop("code")
        asset, created = Asset.objects.get_or_create(code=code, defaults=fields)
        if not created:
            return Response({"detail": f"资产代码 {code} 已存在"}, status=status.HTTP_409_CONFLICT)
        return Response(self.get_serializer(asset).data, status=status.HTTP_201_CREATED)


class AssetDetailView(APIView):
    """Return the public asset and the authenticated user's holdings and cash flows."""

    permission_classes = [permissions.IsAuthenticated]

    @staticmethod
    def asset_code(request: Request, code: str | None) -> str:
        """Preserve exact path or query codes, excluding NUL which PostgreSQL rejects."""
        if code is None:
            code = request.query_params.get("code")
        if not code or "\x00" in code:
            raise Http404
        return code

    @extend_schema(responses=AssetDetailSerializer)
    def get(self, request: Request, code: str | None = None) -> Response:
        """Compute the return using only this asset's positions and payments in transit."""
        asset = get_object_or_404(Asset, code=self.asset_code(request, code))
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


class AssetPriceListView(AssetDetailView):
    """All three series for managing observations outside the detail window."""

    @extend_schema(
        parameters=[OpenApiParameter("code", str, required=True), AssetPriceDatesSerializer],
        responses=PriceSerializer(many=True),
    )
    def get(self, request: Request, code: str | None = None) -> Response:
        """Return only public prices, including historical IOPV."""
        asset = get_object_or_404(Asset, code=self.asset_code(request, code))
        interval = AssetPriceDatesSerializer(data=request.query_params.dict())
        interval.is_valid(raise_exception=True)
        params = interval.validated_data
        prices = asset.prices.filter(date__range=(params["from"], params["to"])).order_by(
            "-date", "kind"
        )
        return Response(PriceSerializer(prices, many=True).data)


class AssetPriceWriteView(AssetDetailView):
    """Insert or promote a shared price and repair the affected settlements atomically."""

    @extend_schema(request=AssetPriceWriteSerializer, responses=PriceSerializer)
    def post(self, request: Request, code: str | None = None) -> Response:
        """Source and provider are controlled by the server."""
        asset = get_object_or_404(Asset, code=self.asset_code(request, code))
        fields = AssetPriceWriteSerializer(data=request.data)
        fields.is_valid(raise_exception=True)
        price = AssetPrice(asset=asset, source=AssetPrice.Source.MANUAL, **fields.validated_data)
        try:
            store_quotes(prices=[price])
        except (DataError, ArithmeticError):
            return Response({"detail": "价格回补超出可计算或存储范围"}, status=400)
        return Response(PriceSerializer(price).data)


class AssetPriceDeleteView(AssetDetailView):
    """Remove only a manually entered observation."""

    @extend_schema(parameters=[AssetPriceKeySerializer], responses={204: None})
    def delete(self, request: Request, code: str | None = None) -> Response:
        """Check provenance inside the same quote lock as settlement and sync."""
        asset = get_object_or_404(Asset, code=self.asset_code(request, code))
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


class AssetPriceRangeView(AssetPriceWriteView, AssetPriceDeleteView):
    """Return actual observations without filling closed or unquoted days."""

    @extend_schema(
        parameters=[AssetPriceRangeSerializer], responses=PricePointSerializer(many=True)
    )
    def get(self, request: Request, code: str | None = None) -> Response:
        """Select one public series without exposing any owner's holdings."""
        code = self.asset_code(request, code)
        if not request.query_params and Asset.objects.filter(code=f"{code}/prices").exists():
            # Django also decodes old detail links such as A%2Fprices to this path.
            # A range request always supplies dates, so it remains unambiguous.
            return super().get(request, f"{code}/prices")
        asset = get_object_or_404(Asset, code=code)
        # DRF treats a blank HTML choice as omitted. Only an absent kind defaults to NAV.
        interval = AssetPriceRangeSerializer(data=request.query_params.dict())
        interval.is_valid(raise_exception=True)
        params = interval.validated_data
        prices = asset.prices.filter(
            kind=params["kind"], date__range=(params["from"], params["to"])
        ).order_by("date")
        return Response(PricePointSerializer(prices, many=True).data)


@extend_schema_view(
    get=extend_schema(parameters=[OpenApiParameter("code", str, required=True)]),
    post=extend_schema(parameters=[OpenApiParameter("code", str, required=True)]),
    delete=extend_schema(parameters=[OpenApiParameter("code", str, required=True)]),
)
class AssetPriceRangeByCodeView(AssetPriceRangeView):
    """Manage prices for exact catalog codes that cannot safely travel as URL path segments."""


class SyncPricesView(AssetDetailView):
    """手动触发价格与汇率同步。

    POST /api/portfolio/assets/sync/  返回同步结果与成功 / 失败清单
    """

    @extend_schema(responses=AssetDetailSerializer)
    def get(self, request: Request, code: str | None = "sync") -> Response:
        """The catalog may contain an asset named sync at this same URL."""
        return super().get(request, code)

    @extend_schema(
        request=None,
        responses={200: SyncPricesResponseSerializer},
        description=(
            "手动触发持仓资产的最新价格与外币汇率同步。"
            "返回两个数据源的同步结果（成功/失败计数与失败清单），以及同步截止时间 as_of。"
        ),
    )
    def post(self, request: Request) -> Response:
        """拉取当前账本需要的行情并记录各源结果。"""
        return Response(sync_quotes(current_user(request)))
