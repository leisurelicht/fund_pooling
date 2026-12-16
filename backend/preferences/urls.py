"""当前登录用户的偏好。"""

from django.urls import path

from preferences.views import PreferencesView

# Django URL namespace.
app_name = "preferences"
urlpatterns = [
    path("", PreferencesView.as_view(), name="preferences"),
]
