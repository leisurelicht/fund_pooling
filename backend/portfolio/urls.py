"""持仓管理的 API 路由（挂载在 ``/api/portfolio/`` 下）。"""

from django.urls import path, re_path

from market_data.api import ASSET_CODE_PATH
from portfolio.views import (
    AssetDetailByCodeView,
    AssetDetailView,
    PositionListView,
    SummaryView,
)

# Django URL namespace.
app_name = "portfolio"

urlpatterns = [
    path("summary/", SummaryView.as_view(), name="summary"),
    path("positions/", PositionListView.as_view(), name="position-list"),
    path("asset-detail/", AssetDetailByCodeView.as_view(), name="asset-detail-by-code"),
    re_path(rf"^assets/{ASSET_CODE_PATH}/$", AssetDetailView.as_view(), name="asset-detail"),
]
