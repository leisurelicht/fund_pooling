"""Validate the independent lifecycle of daily snapshots on PostgreSQL."""

from datetime import date
from io import StringIO
from unittest.mock import patch
from uuid import uuid4

from django.contrib.auth.models import User
from django.core.management import call_command
from django.db import IntegrityError, connection, transaction
from django.test import TransactionTestCase

from channels.models import UserChannel
from market_data.models import Asset, AssetPrice
from market_data.services.quotes import store_quotes
from preferences.models import UserPreferences
from quote_sync.models import QuoteSyncState
from snapshots.models import (
    DailySnapshot,
    SnapshotFxDependency,
    SnapshotPriceDependency,
    SnapshotQuoteUse,
    SnapshotRebuild,
)
from snapshots.rebuilds import run_rebuild
from snapshots.settlement import settle_day
from transactions.models import Transaction


class SnapshotMigrationTests(TransactionTestCase):
    """Dropping derived data must leave the ledger and the user's choices intact."""

    def test_quote_migration_keeps_the_calendar_cursor_and_existing_closes(self) -> None:
        """Upgrade a populated pre-quote table and reject incomplete work descriptions."""
        owner = User.objects.create_user("pending", email="pending@example.test")
        day = date(2026, 1, 5)
        settle_day(owner, day)
        snap = DailySnapshot.objects.get(user=owner)
        job = SnapshotRebuild.objects.create(user=owner, from_date=day)
        self.addCleanup(call_command, "migrate", interactive=False, verbosity=0)
        call_command("migrate", "snapshots", "0003", interactive=False, verbosity=0)
        call_command("migrate", "snapshots", interactive=False, verbosity=0)
        snap.refresh_from_db()
        job.refresh_from_db()
        self.assertEqual((snap.user_id, snap.date), (owner.pk, day))
        self.assertIsNotNone(snap.updated_at)
        self.assertEqual((job.from_date, job.quote_request), (day, None))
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
        SnapshotRebuild.objects.create(user=owner, from_date=day)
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

    def test_existing_final_prices_are_indexed_and_work_survives_a_rollback(self) -> None:
        """Upgrade old snapshots, preserve a partial job and downgrade a queued revision."""
        first, later = date(2026, 1, 5), date(2026, 1, 7)
        user = User.objects.create_user("before", email="before@example.test")
        peer = User.objects.create_user("pending", email="pending@example.test")
        channel = UserChannel.objects.create(user=user, name="个人渠道")
        asset = Asset.objects.create(code="MIGRATE", name="旧持仓", type="index")
        Transaction.objects.create(
            user=user,
            asset=asset,
            channel=channel,
            type="buy",
            venue="otc",
            trade_date=first,
            confirm_date=first,
            status="confirmed",
            shares=100,
            amount=1000,
            confirmed_amount=1000,
            nav=10,
        )
        for day in (first, later):
            AssetPrice.objects.create(asset=asset, date=day, kind="nav", price=11)
            settle_day(user, day)
            settle_day(peer, day)
        token = uuid4()
        job = SnapshotRebuild.objects.create(
            user=peer,
            from_date=later,
            error="需检查",
            quote_request=token,
            quote_from=first,
            quote_to=later,
        )
        initial_ids = list(user.snapshots.values_list("pk", flat=True))
        stamp = job.updated_at
        self.addCleanup(call_command, "migrate", interactive=False, verbosity=0)

        def upgrade() -> None:
            call_command("migrate", "snapshots", "0004", interactive=False, verbosity=0)
            call_command("migrate", "snapshots", interactive=False, verbosity=0)

        upgrade()
        self.assertFalse(SnapshotQuoteUse.objects.exists())
        self.assertEqual(SnapshotRebuild.objects.get(user=user).reprice_dates, [first, later])
        job.refresh_from_db()
        self.assertEqual((job.reprice_dates, job.from_date, job.error), ([first], later, "需检查"))
        self.assertEqual(
            (job.quote_from, job.quote_to, job.quote_request, job.updated_at),
            (first, later, token, stamp),
        )
        run_rebuild(user.pk)
        self.assertEqual(list(user.snapshots.values_list("pk", flat=True)), initial_ids)
        self.assertEqual(SnapshotQuoteUse.objects.filter(snapshot__user=user).count(), 2)
        store_quotes(
            prices=[AssetPrice(asset=asset, date=first, kind="nav", price=12, source="manual")]
        )
        self.assertEqual(SnapshotRebuild.objects.get(user=user).reprice_dates, [first])
        upgrade()
        self.assertEqual(SnapshotRebuild.objects.get(user=user).from_date, first)
