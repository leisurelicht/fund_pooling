"""持仓管理的 API 路由（挂载在 ``/api/portfolio/`` 下）。"""

from django.urls import path

from portfolio.views import AssetListCreateView, ChannelDetailView, ChannelListCreateView

app_name = "portfolio"

urlpatterns = [
    path("assets/", AssetListCreateView.as_view(), name="asset-list"),
    path("channels/", ChannelListCreateView.as_view(), name="channel-list"),
    path("channels/<int:pk>/", ChannelDetailView.as_view(), name="channel-detail"),
]
