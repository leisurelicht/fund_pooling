from typing import Any

from django.contrib import admin
from django.db import models, transaction
from django.http import Http404, HttpRequest

from accounts.locks import lock_user
from channels.models import Channel, UserChannel
from channels.services import promote_default


@admin.register(Channel)
class ChannelAdmin(admin.ModelAdmin):  # type: ignore[type-arg]
    """维护公共预置平台。"""

    list_display = ("name", "type")
    search_fields = ("name",)
    list_filter = ("type",)


@admin.register(UserChannel)
class UserChannelAdmin(admin.ModelAdmin):  # type: ignore[type-arg]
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

    @transaction.atomic
    def save_model(self, request: HttpRequest, obj: UserChannel, form: Any, change: bool) -> None:
        """与 API 共用用户锁，防止旧表单覆盖并发的归档与默认变更。"""
        user = lock_user(obj.user_id)
        if change:
            current = UserChannel.objects.filter(user=user, pk=obj.pk).first()
            if current is None:
                raise Http404
            for field in ("is_default", "is_archived"):
                if field not in form.changed_data:
                    setattr(obj, field, getattr(current, field))
        if obj.is_archived:
            obj.is_default = False
        if obj.is_default:
            UserChannel.objects.filter(user=user, is_default=True).exclude(pk=obj.pk).update(
                is_default=False
            )
        super().save_model(request, obj, form, change)
        promote_default(user)

    @transaction.atomic
    def delete_model(self, request: HttpRequest, obj: UserChannel) -> None:
        """删除后为同一用户补齐默认渠道。"""
        user = lock_user(obj.user_id)
        super().delete_model(request, obj)
        promote_default(user)

    @transaction.atomic
    def delete_queryset(self, request: HttpRequest, queryset: models.QuerySet[UserChannel]) -> None:
        """批量删除按用户主键顺序加锁，限定为已锁定账本的选中记录。"""
        rows = list(queryset.values_list("pk", "user_id"))
        users = [lock_user(pk) for pk in sorted({owner for _, owner in rows})]
        super().delete_queryset(request, queryset.filter(pk__in=[pk for pk, _ in rows]))
        for user in users:
            promote_default(user)
