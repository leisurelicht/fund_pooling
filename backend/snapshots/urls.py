"""每日快照与区间重算接口。"""

from django.urls import path

from snapshots.views import SnapshotListView, SnapshotRecalculateView

# Django URL namespace.
app_name = "snapshots"
urlpatterns = [
    path("", SnapshotListView.as_view(), name="list"),
    path("recalculate/", SnapshotRecalculateView.as_view(), name="recalculate"),
]
