"""定投计划列表、创建和变更。"""

from django.urls import path

from sips.views import SIPPlanListView, SIPPlanUpdateView

# Django URL namespace.
app_name = "sips"
urlpatterns = [
    path("", SIPPlanListView.as_view(), name="plan-list"),
    path("<int:pk>/", SIPPlanUpdateView.as_view(), name="plan-update"),
]
