"""账号偏好的后台管理。"""

from django.contrib import admin
from django.http import HttpRequest

from core.admin import VersionedAdmin
from preferences.models import UserPreferences


@admin.register(UserPreferences)
class UserPreferencesAdmin(VersionedAdmin):
    """按用户查询外观和同步开关。"""

    list_display = ("user", "theme", "green_up", "price_sync_enabled", "fx_sync_enabled")
    list_select_related = ("user",)
    search_fields = ("user__username",)
    autocomplete_fields = ("user",)

    def get_readonly_fields(
        self, request: HttpRequest, obj: UserPreferences | None = None
    ) -> tuple[str, ...]:
        """已有偏好不能转移给另一个账号。"""
        return ("user", "updated_at") if obj else ("updated_at",)
