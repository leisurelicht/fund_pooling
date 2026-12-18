"""Historical quote recovery through the same background worker as calendar replay."""

from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta
from decimal import Decimal
from io import StringIO
from threading import Event
from typing import Any
from unittest.mock import patch

from django.contrib.auth.models import User
from django.core.management import call_command
from django.db import DataError, connection, transaction
from django.test import TransactionTestCase, override_settings
from django.urls import reverse

from channels.models import UserChannel
from core.tests.clients import open_page
from data_management.services import clear_data
from market_data.calendar import ONE_DAY, SHANGHAI
from market_data.models import Asset, AssetPrice, FxRate
from market_data.providers import sources
from market_data.services.quotes import lock_market_data, store_quotes
from preferences.models import UserPreferences
from quote_sync.models import QuoteSyncState
from quote_sync.results import failure
from snapshots import rebuilds, settlement
from snapshots.gaps import detect_snapshot_gaps
from snapshots.models import DailySnapshot, SnapshotRebuild
from snapshots.rebuilds import recalculate_range, run_rebuild
from snapshots.settlement import settle_day
from transactions.models import Transaction


class SnapshotQuoteTests(TransactionTestCase):
    """A pre-existing book on Thursday morning, before any Thursday source is due."""

    mon = date(2026, 11, 16)
    tue = date(2026, 11, 17)
    wed = date(2026, 11, 18)
    morning = datetime(2026, 11, 19, 10, tzinfo=SHANGHAI)

    def setUp(self) -> None:
        """Keep all network access at the provider boundary and use real PostgreSQL locks."""
        self.clock = self.enterContext(
            patch("django.utils.timezone.now", return_value=self.morning)
        )
        self.prices = self.enterContext(patch.object(sources, "fund_prices", return_value={}))
        self.rates = self.enterContext(patch.object(sources, "usd_cny_rates", return_value={}))
        self.user = User.objects.create_user("history", email="history@example.test")
        open_page(self.client, self.user)
        self.bank = UserChannel.objects.create(user=self.user, name="银行")
        self.asset = Asset.objects.create(code="HISTORY", name="历史基金", type="index")

    def buy(self, *, usd: bool = False) -> Transaction:
        """Insert a confirmed purchase without notifying the replay worker."""
        if usd:
            self.asset.currency = "USD"
            self.asset.save(update_fields=["currency"])
        return Transaction.objects.create(
            user=self.user,
            asset=self.asset,
            channel=self.bank,
            trade_date=self.mon,
            confirm_date=self.mon,
            type="buy",
            venue="otc",
            status="confirmed",
            amount=100,
            confirmed_amount=100,
            shares=10,
            nav=10,
            fx_rate=7 if usd else 1,
        )

    def status(self) -> dict[str, Any]:
        """Read the same status as a browser watching a manual or automatic repair."""
        return self.client.get(reverse("snapshots:rebuild-status")).json()

    def test_detected_gap_recovers_prices_fx_and_returns_before_close(self) -> None:
        """One request per series across commits, with no second calendar replay."""
        order = self.buy(usd=True)
        self.prices.return_value = {
            self.mon: Decimal(10),
            self.tue: Decimal(11),
            self.wed: Decimal(12),
        }
        self.rates.return_value = {
            self.mon: Decimal(7),
            self.tue: Decimal("7.5"),
            self.wed: Decimal(8),
        }
        self.assertEqual(detect_snapshot_gaps(), 1)
        with (
            patch.object(rebuilds, "BATCH_SIZE", 1),
            patch.object(settlement, "_write_snapshot", wraps=settlement._write_snapshot) as write,
        ):
            call_command("rebuild_snapshots")
            self.assertEqual(write.call_count, 4)  # opening reference plus three closes
        self.prices.assert_called_once()
        self.assertTrue({self.mon, self.tue, self.wed} <= self.prices.call_args.args[2])
        self.rates.assert_called_once_with({self.mon, self.tue, self.wed})
        self.assertFalse(SnapshotRebuild.objects.exists())
        self.assertEqual(detect_snapshot_gaps(), 0)
        closes = self.user.snapshots.filter(baseline_only=False).order_by("date")
        self.assertEqual(
            list(
                closes.values_list(
                    "total_market_value", "daily_gain", "missing_price", "missing_fx"
                )
            ),
            [(700, 0, 0, 0), (825, 125, 0, 0), (960, 135, 0, 0)],
        )
        order.refresh_from_db()
        self.assertEqual((order.fx_rate, order.nav), (7, 10))
        report = self.client.get(reverse("analytics:performance"), {"range": "all"}).json()
        self.assertEqual(report["months"][0]["gain"], "260.00")
        self.assertEqual(report["points"][-1]["total_gain"], "260.00")

    def test_recover_provisional_mark_only_in_requested_range(self) -> None:
        """A usable earlier NAV does not eliminate Tuesday's dependency or require Wednesday."""
        self.buy()
        AssetPrice.objects.create(
            asset=self.asset, kind="nav", date=self.mon, price=10, source="manual"
        )
        for day in (self.mon, self.tue, self.wed):
            settle_day(self.user, day)
        before = self.status()
        self.assertEqual(self.user.snapshots.get(date=self.tue).missing_price, 0)
        self.prices.return_value = {self.tue: Decimal(12)}
        recalculate_range(self.user, self.tue, self.tue)
        self.assertEqual(self.status()["status"], "syncing")
        self.prices.assert_not_called()
        self.clock.return_value = self.morning + timedelta(minutes=1)
        call_command("rebuild_snapshots")
        self.prices.assert_called_once_with(self.asset, "nav", {self.tue})
        self.rates.assert_not_called()
        self.assertEqual(self.user.snapshots.get(date=self.tue).daily_gain, 20)
        self.assertTrue(self.user.snapshots.get(date=self.wed).price_dependencies.exists())
        self.assertEqual(AssetPrice.objects.get(date=self.mon).source, "manual")
        after = self.status()
        self.assertEqual(after["settled_count"], before["settled_count"])
        self.assertNotEqual(after["history_updated_at"], before["history_updated_at"])

    def test_preceding_mark_can_be_the_only_missing_input(self) -> None:
        """A complete Tuesday valuation can still need Monday's NAV to calculate its gain."""
        self.buy()
        AssetPrice.objects.create(asset=self.asset, kind="nav", date=self.tue, price=12)
        settle_day(self.user, self.mon)
        recalculate_range(self.user, self.tue, self.tue)
        snap = self.user.snapshots.get(date=self.tue)
        self.assertEqual((snap.missing_price, snap.daily_gain), (0, None))
        self.prices.return_value = {self.mon: Decimal(11)}
        run_rebuild(self.user.pk)
        self.assertIn(self.mon, self.prices.call_args.args[2])
        self.assertNotIn(self.tue, self.prices.call_args.args[2])
        snap.refresh_from_db()
        self.assertEqual((snap.total_market_value, snap.daily_gain), (120, 10))
        self.assertFalse(snap.price_dependencies.exists())

    def test_prior_valuation_alternatives_are_not_independent_errors(self) -> None:
        """Only the missing baseline day appears when none of its fallbacks are available."""
        self.buy()
        AssetPrice.objects.create(asset=self.asset, kind="nav", date=self.tue, price=12)
        settle_day(self.user, self.mon)
        recalculate_range(self.user, self.tue, self.tue)
        run_rebuild(self.user.pk)
        state = QuoteSyncState.objects.get(user=self.user)
        self.assertEqual([f["date"] for f in state.last_sync_failures], [str(self.mon)])

    def test_switches_and_manual_quotes_are_rechecked_after_commit(self) -> None:
        """A delayed worker must honor both a switch change and a quote entered in the interim."""
        self.buy(usd=True)
        prefs = UserPreferences.objects.create(
            user=self.user, price_sync_enabled=False, fx_sync_enabled=False
        )
        recalculate_range(self.user, self.mon, self.mon)
        self.assertFalse(SnapshotRebuild.objects.exists())
        prefs.price_sync_enabled = prefs.fx_sync_enabled = True
        prefs.save()
        recalculate_range(self.user, self.mon, self.mon)
        prefs.price_sync_enabled = False
        prefs.save()
        self.rates.return_value = {self.mon: Decimal(8)}
        run_rebuild(self.user.pk)
        self.prices.assert_not_called()
        self.rates.assert_called_once_with({self.mon})
        self.assertEqual(self.user.snapshots.get().missing_fx, 0)
        prefs.price_sync_enabled = True
        prefs.save()
        recalculate_range(self.user, self.mon, self.mon)
        store_quotes(
            prices=[
                AssetPrice(asset=self.asset, date=self.mon, kind="nav", price=11, source="manual")
            ]
        )
        run_rebuild(self.user.pk)
        self.prices.assert_not_called()
        self.rates.assert_called_once()
        self.assertEqual(self.user.snapshots.get().total_market_value, 880)
        self.assertFalse(SnapshotRebuild.objects.exists())

    def test_failure_is_not_retried_every_minute_and_does_not_erase_other_failures(self) -> None:
        """Keep missing inputs for the next sync without blocking the successful FX repair."""
        self.buy(usd=True)
        other = failure("OTHER", "nav", self.wed, "其他基金未披露")
        state = QuoteSyncState.objects.create(user=self.user, last_sync_failures=[other])
        self.prices.side_effect = sources.QuoteSourceError("净值暂不可用")
        self.rates.return_value = {self.mon: Decimal(8)}
        recalculate_range(self.user, self.mon, self.mon)
        for _ in range(2):
            call_command("rebuild_snapshots")
        self.prices.assert_called_once()
        self.rates.assert_called_once_with({self.mon})
        self.assertFalse(SnapshotRebuild.objects.exists())
        snap = self.user.snapshots.get()
        self.assertEqual((snap.missing_price, snap.missing_fx), (1, 0))
        self.assertTrue(snap.price_dependencies.exists())
        state.refresh_from_db()
        self.assertEqual(
            state.last_sync_failures,
            [failure(self.asset.code, "nav", self.mon, "净值暂不可用"), other],
        )
        self.prices.side_effect = None
        self.prices.return_value = {self.mon: Decimal(11)}
        recalculate_range(self.user, self.mon, self.mon)
        run_rebuild(self.user.pk)
        self.rates.assert_called_once()
        state.refresh_from_db()
        self.assertEqual(state.last_sync_failures, [other])
        self.assertEqual(self.user.snapshots.get().total_market_value, 880)

    @override_settings(SNAPSHOT_REBUILD_ON_COMMIT=True)
    def test_manual_post_returns_before_fetch_and_cron_does_not_duplicate_it(self) -> None:
        """Hold the real provider thread while verifying status and access to both locks."""
        self.buy()
        settle_day(self.user, self.mon - ONE_DAY)
        started = Event()
        release = Event()

        def slow(*_args: object) -> dict[date, Decimal]:
            started.set()
            if not release.wait(10):
                raise TimeoutError
            return {self.mon: Decimal(11)}

        self.prices.side_effect = slow
        with ThreadPoolExecutor(max_workers=1) as pool, patch.object(rebuilds, "_executor", pool):
            try:
                response = self.client.post(
                    reverse("snapshots:recalculate"),
                    {"from_date": str(self.mon), "to_date": str(self.mon)},
                    content_type="application/json",
                )
                self.assertEqual(response.status_code, 200, response.content)
                self.assertTrue(started.wait(5))
                status = self.status()
                self.assertEqual(status["status"], "syncing")
                self.assertEqual(
                    status["ranges"], [{"from_date": str(self.mon), "to_date": str(self.mon)}]
                )
                with transaction.atomic():
                    with connection.cursor() as cursor:
                        cursor.execute("SET LOCAL lock_timeout = '1s'")
                    lock_market_data(writing=True)
                    User.objects.select_for_update(nowait=True).get(pk=self.user.pk)
                call_command("rebuild_snapshots")
                self.prices.assert_called_once()
            finally:
                release.set()
        self.assertEqual(self.status()["status"], "idle")
        self.assertEqual(self.user.snapshots.get(date=self.mon).daily_gain, 10)

    def test_interrupted_replay_resumes_quotes_without_rewriting_days(self) -> None:
        """A crash between the last commit and the first download leaves durable work."""
        self.buy()
        self.prices.return_value = {
            self.mon: Decimal(11),
            self.tue: Decimal(12),
            self.wed: Decimal(13),
        }
        self.assertEqual(detect_snapshot_gaps(), 1)
        with (
            patch.object(rebuilds, "_sync_pending", side_effect=InterruptedError),
            self.assertRaises(InterruptedError),
        ):
            run_rebuild(self.user.pk)
        self.assertEqual(self.status()["status"], "syncing")
        self.prices.assert_not_called()
        with patch.object(rebuilds, "recalculate_days") as replay:
            call_command("rebuild_snapshots")
            replay.assert_not_called()
        self.prices.assert_called_once()
        self.assertEqual(self.user.snapshots.get(date=self.wed).daily_gain, 10)
        self.assertFalse(SnapshotRebuild.objects.exists())

    def test_clear_during_download_cannot_recreate_the_book(self) -> None:
        """Shared quotes can finish, while personal data and job state remain cleared."""
        self.buy()
        recalculate_range(self.user, self.mon, self.mon)

        def clear(*_args: object) -> dict[date, Decimal]:
            clear_data(self.user)
            return {self.mon: Decimal(11)}

        self.prices.side_effect = clear
        run_rebuild(self.user.pk)
        self.prices.assert_called_once()
        self.assertTrue(AssetPrice.objects.filter(asset=self.asset, date=self.mon).exists())
        self.assertFalse(QuoteSyncState.objects.exists())
        self.assertFalse(self.user.snapshots.exists())
        self.assertFalse(SnapshotRebuild.objects.exists())

    def test_new_range_during_download_is_not_acknowledged_with_the_old_one(self) -> None:
        """A second replay can add requirements before the first response arrives."""
        self.buy()
        recalculate_range(self.user, self.mon, self.mon)

        def extend(*_args: object) -> dict[date, Decimal]:
            if self.prices.call_count == 1:
                recalculate_range(self.user, self.tue, self.tue)
                return {self.mon: Decimal(11)}
            return {self.tue: Decimal(12)}

        self.prices.side_effect = extend
        run_rebuild(self.user.pk)
        self.assertEqual(self.prices.call_count, 2)
        self.assertEqual(self.prices.call_args.args[2], {self.tue})
        self.assertEqual(self.user.snapshots.get(date=self.tue).daily_gain, 10)
        self.assertFalse(SnapshotRebuild.objects.exists())

    def test_failed_calendar_day_does_not_block_quotes_for_completed_prefix(self) -> None:
        """Recover Monday while keeping Tuesday's original manual repair cursor and error."""
        self.buy()
        self.assertEqual(detect_snapshot_gaps(), 1)
        write = settlement._write_snapshot

        def fail(
            user: User, day: date, prev: DailySnapshot | None, *, reprice_only: bool = False
        ) -> tuple[DailySnapshot, bool]:
            if day == self.tue:
                raise DataError
            return write(user, day, prev, reprice_only=reprice_only)

        self.prices.return_value = {self.mon: Decimal(11)}
        with patch.object(settlement, "_write_snapshot", fail):
            run_rebuild(self.user.pk)
        self.assertEqual(self.user.snapshots.get(date=self.mon).daily_gain, 10)
        self.assertEqual(self.status()["status"], "failed")
        job = SnapshotRebuild.objects.get()
        self.assertEqual((job.from_date, job.quote_request), (self.tue, None))
        call_command("rebuild_snapshots")
        self.prices.assert_called_once()

    def test_historical_single_day_command_uses_the_same_queue(self) -> None:
        """A historical close with no pre-sync also requests just the missing prices."""
        self.buy()
        self.prices.return_value = {self.mon: Decimal(11)}
        call_command("settle_snapshot", "--date", str(self.mon), stdout=StringIO())
        self.assertEqual(self.status()["status"], "syncing")
        call_command("rebuild_snapshots")
        self.prices.assert_called_once()
        self.assertEqual(self.user.snapshots.get().total_market_value, 110)
        self.assertFalse(FxRate.objects.exists())
