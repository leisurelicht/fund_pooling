"""按用户触发行情同步，读取最近结果。"""

from django.urls import path

from quote_sync.views import QuoteSyncStatusView, QuoteSyncView

# Django URL namespace.
app_name = "quote_sync"
urlpatterns = [
    path("", QuoteSyncView.as_view(), name="sync"),
    path("status/", QuoteSyncStatusView.as_view(), name="status"),
]
