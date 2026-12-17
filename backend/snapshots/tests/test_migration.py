"""Validate the independent lifecycle of daily snapshots on PostgreSQL."""

from datetime import date

from django.contrib.auth.models import User
from django.core.management import call_command
from django.db import connection
from django.test import TransactionTestCase

from channels.models import UserChannel
from market_data.models import Asset
from preferences.models import UserPreferences
from quote_sync.models import QuoteSyncState
from snapshots.models import DailySnapshot, SnapshotFxDependency, SnapshotPriceDependency
from snapshots.settlement import settle_day
from transactions.models import Transaction


class SnapshotMigrationTests(TransactionTestCase):
    """Dropping derived data must leave the ledger and the user's choices intact."""

    def test_rebuild_snapshots_from_ledger(self) -> None:
        """An existing purchase and its settings survive removing all three snapshot tables."""
        day = date(2026, 1, 5)
        owner = User.objects.create_user("buyer", email="buyer@example.test")
        settings = UserPreferences.objects.create(user=owner, price_sync_enabled=False)
        state = QuoteSyncState.objects.create(user=owner)
        asset = Asset.objects.create(code="TEST", name="测试基金")
        channel = UserChannel.objects.create(user=owner, name="个人渠道", type="bank")
        order = Transaction.objects.create(
            user=owner,
            asset=asset,
            channel=channel,
            amount=100,
            type="buy",
            venue="otc",
            trade_date=day,
        )
        self.assertTrue(settle_day(owner, day))
        self.addCleanup(call_command, "migrate", interactive=False, verbosity=0)
        call_command("migrate", "snapshots", "zero", interactive=False, verbosity=0)
        tables = connection.introspection.table_names()
        for model in (DailySnapshot, SnapshotPriceDependency, SnapshotFxDependency):
            self.assertNotIn(model._meta.db_table, tables)
        state.refresh_from_db()
        settings.refresh_from_db()
        self.assertFalse(settings.price_sync_enabled)
        order.refresh_from_db()
        self.assertEqual((order.channel, order.asset), (channel, asset))
        call_command("migrate", "snapshots", interactive=False, verbosity=0)
        self.assertFalse(DailySnapshot.objects.exists())
        self.assertTrue(settle_day(owner, day))
        self.assertEqual(owner.snapshots.get(date=day).in_transit, 100)
