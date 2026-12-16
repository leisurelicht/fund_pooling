"""渠道管理 API。"""

from django.urls import path

from .views import ChannelDetailView, ChannelListCreateView, PresetListView

app_name = "channels"
urlpatterns = [
    path("presets/", PresetListView.as_view(), name="preset-list"),
    path("", ChannelListCreateView.as_view(), name="channel-list"),
    path("<int:pk>/", ChannelDetailView.as_view(), name="channel-detail"),
]
