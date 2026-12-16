"""账号偏好的后台管理。"""

from django.contrib import admin

from preferences.models import UserPreferences


@admin.register(UserPreferences)
class UserPreferencesAdmin(admin.ModelAdmin):  # type: ignore[type-arg]
    """按用户查询外观和同步开关。"""

    list_display = ("user", "theme", "green_up", "price_sync_enabled", "fx_sync_enabled")
    list_select_related = ("user",)
    search_fields = ("user__username",)
    autocomplete_fields = ("user",)
    readonly_fields = ("updated_at",)
