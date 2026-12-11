"""持仓管理的 API 路由（挂载在 ``/api/portfolio/`` 下）。"""

from django.urls import path

from portfolio.views import (
    AssetListCreateView,
    ChannelDetailView,
    ChannelListCreateView,
    PositionListView,
    SummaryView,
    SyncPricesView,
)

app_name = "portfolio"

urlpatterns = [
    path("summary/", SummaryView.as_view(), name="summary"),
    path("positions/", PositionListView.as_view(), name="position-list"),
    path("assets/", AssetListCreateView.as_view(), name="asset-list"),
    path("assets/sync/", SyncPricesView.as_view(), name="asset-sync"),
    path("channels/", ChannelListCreateView.as_view(), name="channel-list"),
    path("channels/<int:pk>/", ChannelDetailView.as_view(), name="channel-detail"),
]
