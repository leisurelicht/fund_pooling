"""在 PostgreSQL 验证行情同步状态的表归属和独立生命周期。"""

from datetime import date

from django.apps import apps
from django.contrib.auth.models import Permission, User
from django.contrib.contenttypes.models import ContentType
from django.core.management import call_command
from django.db import connection
from django.test import TestCase, TransactionTestCase

from channels.models import UserChannel
from market_data.models import Asset, AssetPrice
from preferences.models import UserPreferences
from quote_sync.models import QuoteSyncState
from sips.models import SIPPlan
from snapshots.settlement import settle_day
from transactions.models import Transaction


class QuoteSyncSchemaTests(TestCase):
    """当前用户与任务结果一对一，状态表独立于持仓与偏好。"""

    def test_table_owner_and_user_relation(self) -> None:
        """核对真实表、用户外键、唯一键以及权限所属应用。"""
        self.assertEqual(list(apps.get_app_config("quote_sync").get_models()), [QuoteSyncState])
        self.assertEqual(list(apps.get_app_config("portfolio").get_models()), [])
        self.assertEqual(QuoteSyncState._meta.db_table, "quote_sync_quotesyncstate")
        table = QuoteSyncState._meta.db_table
        with connection.cursor() as cursor:
            tables = connection.introspection.table_names(cursor)
            self.assertIn(table, tables)
            self.assertNotIn("portfolio_quotesyncstate", tables)
            constraints = connection.introspection.get_constraints(cursor, table)
        self.assertFalse(any("portfolio" in name for name in constraints))
        self.assertTrue(
            any(c["unique"] and c["columns"] == ["user_id"] for c in constraints.values())
        )
        self.assertEqual(
            [(c["columns"], c["foreign_key"]) for c in constraints.values() if c["foreign_key"]],
            [(["user_id"], (User._meta.db_table, "id"))],
        )
        self.assertFalse(
            ContentType.objects.filter(app_label="portfolio", model="quotesyncstate").exists()
        )
        content_type = ContentType.objects.get(app_label="quote_sync", model="quotesyncstate")
        self.assertEqual(
            set(
                Permission.objects.filter(content_type=content_type).values_list(
                    "codename", flat=True
                )
            ),
            {f"{op}_quotesyncstate" for op in QuoteSyncState._meta.default_permissions},
        )


class QuoteSyncMigrationTests(TransactionTestCase):
    """卸载行情同步不会级联回退行情、定投、交易或快照。"""

    def test_reinstall_only_resets_sync_status(self) -> None:
        """重装后保留偏好、持仓的真实来源和已结算的快照。"""
        owner = User.objects.create_user("owner", email="owner@example.test")
        preferences = UserPreferences.objects.create(user=owner, fx_sync_enabled=False)
        QuoteSyncState.objects.create(user=owner)
        day = date(2026, 11, 16)
        asset = Asset.objects.create(code="TEST", type="index")
        price = AssetPrice.objects.create(asset=asset, kind="nav", date=day, price=10)
        channel = UserChannel.objects.create(user=owner, name="银行")
        plan = SIPPlan.objects.create(
            user=owner, asset=asset, channel=channel, start_date=day, amount=100, frequency="daily"
        )
        order = Transaction.objects.create(
            user=owner,
            asset=asset,
            channel=channel,
            sip_plan=plan,
            source="sip",
            trade_date=day,
            confirm_date=day,
            confirmed_amount=100,
            type="buy",
            venue="otc",
            amount=100,
            shares=10,
            status="confirmed",
        )
        self.assertTrue(settle_day(owner, day))
        snapshot = owner.snapshots.get(date=day)
        self.addCleanup(call_command, "migrate", interactive=False, verbosity=0)
        call_command("migrate", "quote_sync", "zero", interactive=False, verbosity=0)
        self.assertNotIn(QuoteSyncState._meta.db_table, connection.introspection.table_names())
        call_command("migrate", "quote_sync", interactive=False, verbosity=0)
        self.assertFalse(QuoteSyncState.objects.exists())
        for row in (preferences, price, plan, order, snapshot):
            row.refresh_from_db()
        self.assertFalse(preferences.fx_sync_enabled)
        self.assertEqual(order.sip_plan, plan)
        self.assertEqual((price.asset, plan.asset, order.asset), (asset, asset, asset))
        self.assertEqual(snapshot.total_market_value, 100)
