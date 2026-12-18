from typing import Any

from django.contrib import admin
from django.db import models
from django.http import HttpRequest
from django.shortcuts import get_object_or_404

from accounts.locks import locked_book, locked_book_selection
from channels.models import Channel, UserChannel
from channels.services import clear_other_defaults, promote_default
from core.admin import VersionedAdmin
from core.errors import ConflictError


@admin.register(Channel)
class ChannelAdmin(admin.ModelAdmin):  # type: ignore[type-arg]
    """维护公共预置平台。"""

    list_display = ("name", "type")
    search_fields = ("name",)
    list_filter = ("type",)


@admin.register(UserChannel)
class UserChannelAdmin(VersionedAdmin):
    """用户渠道管理。"""

    list_display = ("id", "user", "title", "preset", "kind", "is_default", "is_archived")
    list_select_related = ("user", "preset")
    list_filter = ("preset", "is_default", "is_archived")
    search_fields = ("user__username", "name", "preset__name")
    autocomplete_fields = ("user",)
    ordering = ("user", "-is_default", "name")
    list_per_page = 50

    @admin.display(description="渠道名称")
    def title(self, obj: UserChannel) -> str:
        """账本内使用的名称。"""
        return obj.display_name

    @admin.display(description="渠道类型")
    def kind(self, obj: UserChannel) -> str:
        """预置渠道展示目录类型。"""
        return dict(Channel.Type.choices).get(obj.display_type, "未分类")

    def get_readonly_fields(
        self, request: HttpRequest, obj: UserChannel | None = None
    ) -> tuple[str, ...]:
        """交易和定投仍属于原用户，已有渠道不能换账本。"""
        if obj is None:
            return ()
        return ("user", "preset", "type") if obj.preset_id else ("user", "preset")

    def save_model(self, request: HttpRequest, obj: UserChannel, form: Any, change: bool) -> None:
        """与 API 共用用户锁，防止旧表单覆盖并发的归档与默认变更。"""
        with locked_book(obj.user_id) as user:
            if change:
                current = get_object_or_404(
                    UserChannel.objects.select_for_update(), user=user, pk=obj.pk
                )
                self.check_revision(current.updated_at, obj.updated_at)
            elif obj.preset_id:
                get_object_or_404(Channel.objects.select_for_update(), pk=obj.preset_id)
                if UserChannel.objects.filter(user=user, preset_id=obj.preset_id).exists():
                    raise ConflictError("该账本已添加此预置渠道，请刷新后重试。")
            if obj.is_default:
                clear_other_defaults(user, obj.pk)
            if change:
                # Model.clean also clears the default flag when archiving a channel.
                obj.save(update_fields={*form.changed_data, "is_default", "updated_at"})
            else:
                super().save_model(request, obj, form, change)
            promote_default(user)

    def delete_model(self, request: HttpRequest, obj: UserChannel) -> None:
        """删除后为同一用户补齐默认渠道。"""
        with locked_book(obj.user_id) as user:
            super().delete_model(request, obj)
            promote_default(user)

    def delete_queryset(self, request: HttpRequest, queryset: models.QuerySet[UserChannel]) -> None:
        """批量删除后为每个受影响的账本补齐默认渠道。"""
        with locked_book_selection(queryset) as (selected, users):
            super().delete_queryset(request, selected)
            for user in users:
                promote_default(user)
