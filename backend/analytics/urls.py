"""收益分析接口。"""

from django.urls import path

from analytics.views import PerformanceView

# Django URL namespace.
app_name = "analytics"

urlpatterns = [
    path("performance/", PerformanceView.as_view(), name="performance"),
]
