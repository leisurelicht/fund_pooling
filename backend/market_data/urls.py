"""Shared instrument and quote routes under /api/market-data/."""

from django.urls import path, re_path

from market_data.api import ASSET_CODE_PATH
from market_data.views.assets import AssetListCreateView
from market_data.views.fx_rates import FxRateView
from market_data.views.prices import (
    AssetPriceListView,
    AssetPriceRangeByCodeView,
    AssetPriceRangeView,
)

app_name = "market_data"

urlpatterns = [
    path("assets/", AssetListCreateView.as_view(), name="asset-list"),
    path("fx-rates/", FxRateView.as_view(), name="fx-rate-list"),
    path("price-list/", AssetPriceListView.as_view(), name="asset-price-list"),
    path("prices/", AssetPriceRangeByCodeView.as_view(), name="asset-prices-by-code"),
    re_path(
        rf"^assets/{ASSET_CODE_PATH}/prices/$", AssetPriceRangeView.as_view(), name="asset-prices"
    ),
]
