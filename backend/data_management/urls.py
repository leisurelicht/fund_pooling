"""个人账本管理接口。"""

from django.urls import path

from data_management.views import DataClearView, DataStatsView

# Django URL namespace.
app_name = "data_management"

urlpatterns = [
    path("stats/", DataStatsView.as_view(), name="stats"),
    path("clear/", DataClearView.as_view(), name="clear"),
]
