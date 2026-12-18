"""定投计划列表、创建和变更。"""

from django.urls import path

from sips.views import (
    SIPCreateRequestsView,
    SIPCreateRequestView,
    SIPPlanListView,
    SIPPlanUpdateView,
)

# Django URL namespace.
app_name = "sips"
urlpatterns = [
    path("", SIPPlanListView.as_view(), name="plan-list"),
    path("create-requests/", SIPCreateRequestsView.as_view(), name="create-requests"),
    path("create-requests/<uuid:pk>/", SIPCreateRequestView.as_view(), name="create-request"),
    path("<int:pk>/", SIPPlanUpdateView.as_view(), name="plan-update"),
]
