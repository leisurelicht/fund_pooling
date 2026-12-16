"""渠道建表、初始化和空目录恢复。"""

from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from typing import Any

from django.contrib.auth.models import User
from django.core.management import call_command
from django.db import connection, connections
from django.db.migrations.executor import MigrationExecutor
from django.test import TransactionTestCase

from channels.models import Channel, UserChannel
from channels.presets.v1 import PRESETS
from sips.models import SIPPlan
from transactions.models import Transaction


class ChannelMigrationTests(TransactionTestCase):
    """从空库建表与清空后恢复应得到相同的预置目录。"""

    def test_initial_catalog_without_post_migrate(self) -> None:
        """回退到没有渠道表时信号应跳过，重建时迁移本身即写入预置平台。"""
        self.addCleanup(call_command, "migrate", interactive=False, verbosity=0)
        call_command("migrate", "channels", "zero", interactive=False, verbosity=0)
        tables = connection.introspection.table_names()
        self.assertNotIn(Channel._meta.db_table, tables)
        self.assertNotIn(UserChannel._meta.db_table, tables)

        MigrationExecutor(connection).migrate([("channels", "0001_initial")])
        self.assertEqual(Channel.objects.count(), len(PRESETS))
        self.assertEqual(tuple(Channel.objects.order_by("pk").values_list("name", "type")), PRESETS)
        self.assertFalse(UserChannel.objects.exists())

    def test_channel_foreign_keys(self) -> None:
        """交易和定投只引用个人渠道，个人渠道关联用户和可选的预置平台。"""
        with connection.cursor() as cursor:
            for model, column, target in (
                (Transaction, "channel_id", UserChannel),
                (SIPPlan, "channel_id", UserChannel),
                (UserChannel, "preset_id", Channel),
                (UserChannel, "user_id", User),
            ):
                constraints = connection.introspection.get_constraints(cursor, model._meta.db_table)
                self.assertIn(
                    (target._meta.db_table, "id"),
                    [c["foreign_key"] for c in constraints.values() if c["columns"] == [column]],
                )

    def test_flush_and_admin_changes(self) -> None:
        """flush 恢复初始目录，之后的 migrate 保留后台改名、删除和新增。"""
        call_command("flush", interactive=False, verbosity=0)
        self.assertEqual(tuple(Channel.objects.order_by("pk").values_list("name", "type")), PRESETS)
        Channel.objects.filter(name="支付宝").delete()
        Channel.objects.filter(name="招商银行").update(name="自定义银行")
        Channel.objects.create(name="新平台", type="direct")
        expected = list(Channel.objects.values_list("pk", "name", "type"))
        call_command("migrate", interactive=False, verbosity=0)
        self.assertEqual(list(Channel.objects.values_list("pk", "name", "type")), expected)

    def test_concurrent_recovery(self) -> None:
        """两次 migrate 都读到空目录后再同时插入，双方都应成功且每个平台只有一份。"""
        Channel.objects.all().delete()
        inserting = Barrier(2)

        def synchronize(execute: Callable[..., Any], sql: str, *args: Any) -> Any:
            if sql.startswith(f'INSERT INTO "{Channel._meta.db_table}"'):
                inserting.wait(timeout=10)
            return execute(sql, *args)

        def restore() -> None:
            try:
                with connection.execute_wrapper(synchronize):
                    call_command("migrate", interactive=False, verbosity=0)
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=2) as pool:
            workers = [pool.submit(restore) for _ in range(2)]
            for worker in workers:
                worker.result(timeout=15)
        self.assertCountEqual(Channel.objects.values_list("name", "type"), PRESETS)
