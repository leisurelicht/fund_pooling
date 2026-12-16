"""持仓管理的 API 路由（挂载在 ``/api/portfolio/`` 下）。"""

from django.urls import path, re_path

from portfolio.views import (
    AssetDetailByCodeView,
    AssetDetailView,
    DataClearView,
    DataStatsView,
    PositionListView,
    QuoteSyncStatusView,
    SummaryView,
    SyncPricesView,
)

app_name = "portfolio"

urlpatterns = [
    path("sync-status/", QuoteSyncStatusView.as_view(), name="sync-status"),
    path("data/stats/", DataStatsView.as_view(), name="data-stats"),
    path("data/clear/", DataClearView.as_view(), name="data-clear"),
    path("summary/", SummaryView.as_view(), name="summary"),
    path("positions/", PositionListView.as_view(), name="position-list"),
    path("asset-detail/", AssetDetailByCodeView.as_view(), name="asset-detail-by-code"),
    path("assets/sync/", SyncPricesView.as_view(), name="asset-sync"),
    # Previously issued paths can contain encoded slashes or newlines in a catalog code.
    re_path(r"^assets/(?P<code>[\s\S]+)/$", AssetDetailView.as_view(), name="asset-detail"),
]
