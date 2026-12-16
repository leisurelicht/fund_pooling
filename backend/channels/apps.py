from django.apps import AppConfig
from django.db import connections, router
from django.db.models.signals import post_migrate

from channels.presets.v1 import PRESETS


def _ensure_preset_catalog(sender: AppConfig, *, using: str, **_kwargs: object) -> None:
    """仅恢复空目录，保留管理员对已有目录的改动。"""
    channel = sender.get_model("Channel")
    # 部分迁移和回退也会触发信号，此时公共目录表可能不存在。
    if not router.allow_migrate_model(using, channel):
        return
    if channel._meta.db_table not in connections[using].introspection.table_names():
        return

    catalog = channel._default_manager.using(using)
    if catalog.exists():
        return
    catalog.bulk_create(
        [channel(name=name, type=kind) for name, kind in PRESETS],
        ignore_conflicts=True,
    )


class ChannelsConfig(AppConfig):
    """用户购买渠道管理。"""

    name = "channels"
    verbose_name = "渠道管理"

    def ready(self) -> None:
        """连接 post_migrate 信号，确保预置渠道目录非空。"""
        post_migrate.connect(_ensure_preset_catalog, sender=self)
