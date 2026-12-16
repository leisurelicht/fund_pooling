"""渠道迁移保留已有账本和授权。"""

from datetime import date

from django.contrib.admin.models import CHANGE, LogEntry
from django.contrib.auth.models import Group, Permission, User
from django.contrib.contenttypes.models import ContentType
from django.db import IntegrityError, connection, transaction
from django.db.migrations.executor import MigrationExecutor
from django.db.models.deletion import ProtectedError
from django.test import TransactionTestCase

from channels.models import Channel, UserChannel
from portfolio.models import SIPPlan, Transaction


class ChannelMigrationTests(TransactionTestCase):
    """从拆分前的版本升级。"""

    def test_existing_references_and_grants(self) -> None:
        """保留渠道主键、交易、定投和权限关联。"""
        executor = MigrationExecutor(connection)
        latest = executor.loader.graph.leaf_nodes()
        previous = [("portfolio", "0012_snapshot_close_and_sip_amount")]
        executor.migrate([("channels", None)])
        self.addCleanup(lambda: MigrationExecutor(connection).migrate(latest))
        old = executor.loader.project_state(previous).apps
        user = User.objects.create_user("upgrade-channel", email="upgrade@example.test")
        content = ContentType.objects.get(app_label="portfolio", model="channel")
        permission = Permission.objects.get(content_type=content, codename="change_channel")
        group = Group.objects.create(name="渠道维护")
        group.permissions.add(permission)
        user.groups.add(group)
        direct = Permission.objects.get(content_type=content, codename="view_channel")
        user.user_permissions.add(direct)
        channels = old.get_model("portfolio", "Channel").objects
        active = channels.create(
            user_id=user.pk, type="third_party", name="支付宝", is_default=True
        )
        archived = channels.create(user_id=user.pk, type="bank", name="银行", is_archived=True)
        log = LogEntry.objects.create(
            user=user,
            content_type=content,
            object_id=str(active.pk),
            object_repr=active.name,
            action_flag=CHANGE,
        )
        asset = old.get_model("portfolio", "Asset").objects.create(code="CH")
        day = date(2026, 1, 5)
        order = old.get_model("portfolio", "Transaction").objects.create(
            user_id=user.pk,
            asset_id=asset.pk,
            channel_id=archived.pk,
            type="buy",
            venue="otc",
            trade_date=day,
            amount=100,
        )
        plan = old.get_model("portfolio", "SIPPlan").objects.create(
            user_id=user.pk,
            asset_id=asset.pk,
            channel_id=active.pk,
            frequency="daily",
            start_date=day,
            amount=100,
        )

        MigrationExecutor(connection).migrate(latest)
        self.assert_upgraded(log, active.pk, archived.pk, order.pk, plan.pk)

        # 回退时没有目录表，仍须保留新建渠道的有效名称和类型。
        custom = UserChannel.objects.create(
            user=user, preset=Channel.objects.get(name="支付宝"), name="我的支付"
        )
        plain = UserChannel.objects.create(user=user, preset=Channel.objects.get(name="招商银行"))
        MigrationExecutor(connection).migrate([("channels", None)])
        content.refresh_from_db()
        self.assertEqual(content.app_label, "portfolio")
        self.assertEqual(
            old.get_model("portfolio", "Transaction").objects.get(pk=order.pk).channel.pk,
            archived.pk,
        )
        self.assertEqual(
            old.get_model("portfolio", "SIPPlan").objects.get(pk=plan.pk).channel.pk, active.pk
        )
        self.assertEqual(channels.get(pk=custom.pk).name, "我的支付")
        self.assertEqual(channels.get(pk=custom.pk).type, "third_party")
        self.assertEqual(channels.get(pk=plain.pk).name, "招商银行")
        self.assertEqual(channels.get(pk=plain.pk).type, "bank")
        self.assert_channel_foreign_keys("portfolio_channel")

    def assert_channel_foreign_keys(self, table: str) -> None:
        """直接检查物理外键，避免只验证 ORM 能读到关联记录。"""
        with connection.cursor() as cursor:
            for model in (Transaction, SIPPlan):
                constraints = connection.introspection.get_constraints(cursor, model._meta.db_table)
                self.assertIn(
                    (table, "id"),
                    [
                        c["foreign_key"]
                        for c in constraints.values()
                        if c["columns"] == ["channel_id"]
                    ],
                )

    def assert_upgraded(
        self,
        log: LogEntry,
        active_id: int,
        archived_id: int,
        order_id: int,
        plan_id: int,
    ) -> None:
        """旧授权只迁到个人渠道，预置目录不继承授权或私有名称。"""
        user = log.user
        log.refresh_from_db()
        content = log.content_type
        assert content is not None
        self.assertEqual(UserChannel.objects.get(user=user, is_default=True).pk, active_id)
        self.assertEqual(UserChannel.objects.get(user=user, is_archived=True).pk, archived_id)
        self.assertEqual(Transaction.objects.get(pk=order_id).channel.pk, archived_id)
        self.assertEqual(SIPPlan.objects.get(pk=plan_id).channel.pk, active_id)
        self.assertEqual(content.app_label, "channels")
        self.assertEqual(content.model, "userchannel")
        self.assertTrue(user.has_perm("channels.change_userchannel"))
        self.assertTrue(user.has_perm("channels.view_userchannel"))
        self.assertFalse(user.has_perm("channels.change_channel"))
        self.assertFalse(user.has_perm("channels.view_channel"))
        self.assertFalse(UserChannel.objects.exclude(preset=None).exists())
        self.assertFalse(Channel.objects.filter(name="银行").exists())
        self.assertTrue(Channel.objects.filter(name="支付宝").exists())
        self.assertEqual(log.get_edited_object(), UserChannel.objects.get(pk=active_id))
        self.assertEqual(UserChannel.objects.get(pk=active_id).sip_plans.get().pk, plan_id)
        self.assertEqual(UserChannel.objects.get(pk=archived_id).transactions.get().pk, order_id)
        for pk in (active_id, archived_id):
            with self.assertRaises(ProtectedError):
                UserChannel.objects.get(pk=pk).delete()
        with self.assertRaises(IntegrityError), transaction.atomic():
            UserChannel.objects.create(user=user, name="重复默认", type="bank", is_default=True)
        self.assert_channel_foreign_keys(UserChannel._meta.db_table)
        with connection.cursor() as cursor:
            constraints = connection.introspection.get_constraints(
                cursor, UserChannel._meta.db_table
            )
            fks = {
                tuple(c["columns"]): c["foreign_key"]
                for c in constraints.values()
                if c["foreign_key"]
            }
            self.assertEqual(fks[("preset_id",)], (Channel._meta.db_table, "id"))
            self.assertEqual(fks[("user_id",)], (User._meta.db_table, "id"))
