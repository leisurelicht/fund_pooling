"""Validate the independent lifecycle of daily snapshots on PostgreSQL."""

from datetime import date
from io import StringIO
from unittest.mock import patch

from django.contrib.auth.models import User
from django.core.management import call_command
from django.db import IntegrityError, connection, migrations, transaction
from django.db.migrations.loader import MigrationLoader
from django.test import SimpleTestCase, TransactionTestCase

from channels.models import UserChannel
from market_data.models import Asset
from preferences.models import UserPreferences
from quote_sync.models import QuoteSyncState
from snapshots.models import (
    DailySnapshot,
    SnapshotFxDependency,
    SnapshotPriceDependency,
    SnapshotQuoteUse,
    SnapshotRebuild,
)
from snapshots.settlement import settle_day
from transactions.models import Transaction


class SnapshotInitialSchemaTests(SimpleTestCase):
    """An empty installation has no historical closes to process."""

    def test_initial_migration_has_no_data_backfill(self) -> None:
        """Neither installation nor removal should scan the snapshot or rebuild tables."""
        initial = MigrationLoader(None).get_migration("snapshots", "0001_initial")
        self.assertFalse(any(isinstance(op, migrations.RunPython) for op in initial.operations))


class SnapshotMigrationTests(TransactionTestCase):
    """Dropping derived data must leave the ledger and the user's choices intact."""

    def test_initial_migration_creates_quote_uses_and_work_constraints(self) -> None:
        """Check quote lookups and reject jobs without a complete work description."""
        owner = User.objects.create_user("pending", email="pending@example.test")
        day = date(2026, 1, 5)
        SnapshotRebuild.objects.create(user=owner, from_date=day)
        with connection.cursor() as cursor:
            constraints = connection.introspection.get_constraints(
                cursor, SnapshotQuoteUse._meta.db_table
            )
        self.assertIn("snapshot_price_use_idx", constraints)
        self.assertIn("snapshot_fx_use_idx", constraints)
        self.assertIn("unique_snapshot_quote_use", constraints)
        for invalid in ({"from_date": None}, {"quote_from": day}):
            with self.assertRaises(IntegrityError), transaction.atomic():
                SnapshotRebuild.objects.filter(user=owner).update(**invalid)

    def test_rebuild_snapshots_from_ledger(self) -> None:
        """A purchase and settings survive removing snapshot data and pending rebuilds."""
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
        SnapshotRebuild.objects.create(user=owner, from_date=day, reprice_dates=[day])
        self.addCleanup(call_command, "migrate", interactive=False, verbosity=0)
        call_command("migrate", "snapshots", "zero", interactive=False, verbosity=0)
        tables = connection.introspection.table_names()
        removed = (
            DailySnapshot,
            SnapshotPriceDependency,
            SnapshotFxDependency,
            SnapshotQuoteUse,
            SnapshotRebuild,
        )
        for model in removed:
            self.assertNotIn(model._meta.db_table, tables)
        state.refresh_from_db()
        settings.refresh_from_db()
        self.assertFalse(settings.price_sync_enabled)
        order.refresh_from_db()
        self.assertEqual((order.channel, order.asset), (channel, asset))
        call_command("migrate", "snapshots", interactive=False, verbosity=0)
        self.assertFalse(DailySnapshot.objects.exists())
        self.assertFalse(SnapshotRebuild.objects.exists())
        with patch("snapshots.ranges.rebuild_through", return_value=day):
            call_command("detect_snapshot_gaps", stdout=StringIO())
            self.assertEqual(SnapshotRebuild.objects.get().from_date, day)
            call_command("rebuild_snapshots")
        self.assertFalse(SnapshotRebuild.objects.exists())
        self.assertEqual(owner.snapshots.get(baseline_only=True).date, date(2026, 1, 4))
        self.assertEqual(owner.snapshots.get(date=day).in_transit, 100)
