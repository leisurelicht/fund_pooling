"""Historical gap discovery through the same PostgreSQL queue as ledger changes."""

from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta
from io import StringIO
from threading import Barrier
from typing import Any
from unittest.mock import patch
from uuid import uuid4

from django.contrib.auth.models import User
from django.core.management import call_command
from django.db import connections, transaction
from django.test import TransactionTestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from channels.models import UserChannel
from core.tests.clients import open_page
from data_management.services import clear_data
from market_data.calendar import ONE_DAY
from market_data.models import Asset, AssetPrice
from portfolio.domain.valuation import settlement_cutoff
from sips.models import SIPPlan
from snapshots import gaps, settlement
from snapshots.gaps import detect_snapshot_gaps
from snapshots.models import DailySnapshot, SnapshotRebuild
from snapshots.settlement import settle_day
from transactions.models import RedemptionReceipt, Transaction
from transactions.queries import first_posting_dates


class SnapshotGapTests(TransactionTestCase):
    """No transaction service is called when seeding these pre-existing ledgers."""

    friday = date(2026, 11, 27)
    monday = date(2026, 11, 30)
    tuesday = date(2026, 12, 1)
    today = date(2026, 12, 2)

    def setUp(self) -> None:
        """Keep the last due close on Tuesday throughout the scan, even on other hosts."""
        self.clock = self.enterContext(
            patch("django.utils.timezone.now", return_value=settlement_cutoff(self.today) - ONE_DAY)
        )
        self.user = User.objects.create_user("owner", email="owner@example.test")
        self.bank = UserChannel.objects.create(user=self.user, name="银行")
        self.asset = Asset.objects.create(code="GAP", name="历史基金", type="index")
        open_page(self.client, self.user)

    def payment(self, day: date, **extra: Any) -> Transaction:
        """Create a historical debit without emitting a change notification."""
        return Transaction.objects.create(
            user=self.user,
            asset=self.asset,
            channel=self.bank,
            trade_date=day,
            venue="otc",
            type="buy",
            amount=500,
            **extra,
        )

    @override_settings(SNAPSHOT_REBUILD_ON_COMMIT=True)
    def test_untouched_sip_replayed_once_with_real_monthly_returns(self) -> None:
        """Discovery only queues work. The regular worker fills weekends and both months."""
        plan = SIPPlan.objects.create(
            user=self.user,
            channel=self.bank,
            asset=self.asset,
            amount=500,
            frequency="weekly",
            deduction_day=5,
            start_date=self.friday,
        )
        order = self.payment(
            self.friday,
            source="sip",
            sip_plan=plan,
            status="confirmed",
            shares=50,
            confirm_date=self.monday,
            confirmed_amount=500,
            nav=10,
        )
        for day, price in [(self.monday, 11), (self.tuesday, 12)]:
            AssetPrice.objects.create(asset=self.asset, date=day, price=price, kind="nav")
        self.assertFalse(SnapshotRebuild.objects.exists())
        with patch("snapshots.rebuilds._dispatch") as dispatch:
            call_command("detect_snapshot_gaps", stdout=StringIO())
            self.assertEqual(detect_snapshot_gaps(), 0)
            dispatch.assert_not_called()
        self.assertFalse(DailySnapshot.objects.exists())
        self.assertEqual(SnapshotRebuild.objects.get().from_date, self.friday)
        status = self.client.get(reverse("snapshots:rebuild-status")).json()
        self.assertEqual(status["status"], "pending")
        self.assertEqual(
            status["ranges"], [{"from_date": str(self.friday), "to_date": str(self.tuesday)}]
        )
        call_command("rebuild_snapshots")
        history = self.client.get(reverse("snapshots:list")).json()
        self.assertEqual(
            [row["date"] for row in history], [str(self.friday + i * ONE_DAY) for i in range(5)]
        )
        self.assertEqual([row["in_transit"] for row in history], ["500.00"] * 3 + ["0.00"] * 2)
        report = self.client.get(reverse("analytics:performance"), {"range": "all"}).json()
        self.assertEqual([row["gain"] for row in report["months"]], ["50.00", "50.00"])
        self.assertEqual(report["points"][-1]["holding_gain"], "100.00")
        self.assertEqual(plan.transactions.get().pk, order.pk)
        self.assertFalse(SnapshotRebuild.objects.exists())
        idle = self.client.get(reverse("snapshots:rebuild-status")).json()
        self.assertEqual(idle["settled_count"], 6)
        with self.assertNumQueries(2):
            self.assertEqual(detect_snapshot_gaps(), 0)

    def test_interior_and_tail_gaps_rebuild_only_the_affected_suffix(self) -> None:
        """The first missing day invalidates every later return, even after a later close."""
        self.payment(self.friday)
        for day in (self.friday - ONE_DAY, self.friday, self.monday):
            settle_day(self.user, day)
        late = DailySnapshot.objects.get(date=self.monday)
        self.assertEqual(detect_snapshot_gaps(), 1)
        self.assertEqual(SnapshotRebuild.objects.get().from_date, self.friday + ONE_DAY)
        with patch.object(settlement, "_write_snapshot", wraps=settlement._write_snapshot) as write:
            call_command("rebuild_snapshots")
        self.assertEqual(
            [call.args[1] for call in write.call_args_list],
            [self.friday + ONE_DAY, self.monday - ONE_DAY, self.monday, self.tuesday],
        )
        self.assertEqual(DailySnapshot.objects.get(date=self.monday).pk, late.pk)
        self.assertEqual(detect_snapshot_gaps(), 0)
        self.clock.return_value = settlement_cutoff(self.today)
        self.assertEqual(detect_snapshot_gaps(), 1)
        self.assertEqual(SnapshotRebuild.objects.get().from_date, self.today)
        call_command("rebuild_snapshots")
        self.assertEqual(DailySnapshot.objects.get(date=self.today).in_transit, 500)
        self.assertEqual(detect_snapshot_gaps(), 0)

    @timezone.override("Pacific/Kiritimati")
    def test_missed_finalization_only_after_shanghai_cutoff(self) -> None:
        """A stale preview must be finalized, while today's unexpired preview is not a gap."""
        self.payment(self.tuesday)
        self.clock.return_value = settlement_cutoff(self.tuesday) - timedelta(seconds=1)
        settle_day(self.user, self.monday)
        settle_day(self.user, self.tuesday)
        self.assertEqual(detect_snapshot_gaps(), 0)
        self.clock.return_value = settlement_cutoff(self.today) - timedelta(seconds=1)
        settle_day(self.user, self.today)
        self.assertEqual(detect_snapshot_gaps(), 1)
        self.assertEqual(SnapshotRebuild.objects.get().from_date, self.tuesday)
        call_command("rebuild_snapshots")
        self.assertFalse(DailySnapshot.objects.get(date=self.tuesday).pending_close)
        self.assertTrue(DailySnapshot.objects.get(date=self.today).pending_close)
        idle = self.client.get(reverse("snapshots:rebuild-status")).json()
        self.assertEqual(idle["settled_count"], 2)
        self.assertEqual(detect_snapshot_gaps(), 0)
        self.clock.return_value = settlement_cutoff(self.today)
        self.assertEqual(detect_snapshot_gaps(), 1)
        call_command("rebuild_snapshots")
        self.assertFalse(DailySnapshot.objects.filter(pending_close=True).exists())
        self.assertEqual(detect_snapshot_gaps(), 0)

    def test_missing_initial_reference_and_misplaced_reference(self) -> None:
        """An existing first close needs a prior valuation. A reference cannot hide a real day."""
        self.payment(self.tuesday)
        settle_day(self.user, self.tuesday)
        first = DailySnapshot.objects.get()
        self.assertIsNone(first.daily_gain)
        self.assertEqual(detect_snapshot_gaps(), 1)
        call_command("rebuild_snapshots")
        first.refresh_from_db()
        self.assertEqual(first.daily_gain, 0)
        self.assertEqual(DailySnapshot.objects.get(baseline_only=True).date, self.monday)
        self.assertEqual(detect_snapshot_gaps(), 0)
        self.payment(self.monday)
        settle_day(self.user, self.monday - ONE_DAY)
        self.assertEqual(detect_snapshot_gaps(), 1)
        self.assertEqual(SnapshotRebuild.objects.get().from_date, self.monday)
        call_command("rebuild_snapshots")
        self.assertFalse(DailySnapshot.objects.filter(baseline_only=True).exists())
        self.assertEqual(DailySnapshot.objects.get(date=self.monday).in_transit, 500)
        self.assertEqual(detect_snapshot_gaps(), 0)

    def test_merge_does_not_reset_errors_or_later_progress(self) -> None:
        """A scan can advance the queued start but cannot automatically retry a failed book."""
        self.payment(self.friday)
        job = SnapshotRebuild.objects.create(user=self.user, from_date=self.monday, error="待修复")
        self.assertEqual(detect_snapshot_gaps(), 0)
        job.refresh_from_db()
        self.assertEqual((job.error, job.from_date), ("待修复", self.monday))
        job.error = ""
        job.save()
        self.assertEqual(detect_snapshot_gaps(), 1)
        job.refresh_from_db()
        self.assertEqual(job.from_date, self.friday)
        job.from_date = self.friday - ONE_DAY
        job.save()
        self.assertEqual(detect_snapshot_gaps(), 0)
        job.refresh_from_db()
        self.assertEqual(job.from_date, self.friday - ONE_DAY)

    def test_concurrent_scans_and_a_stale_candidate_after_clear(self) -> None:
        """Both scanners see a gap before the lock, but only one can register the book."""
        self.payment(self.friday)
        barrier = Barrier(2, timeout=10)
        candidates = gaps._candidates

        def scan(through: date) -> set[int]:
            result = candidates(through)
            barrier.wait()
            return result

        def worker() -> int:
            try:
                return detect_snapshot_gaps()
            finally:
                connections.close_all()

        with patch.object(gaps, "_candidates", scan), ThreadPoolExecutor(max_workers=2) as pool:
            jobs = [pool.submit(worker) for _ in range(2)]
            self.assertEqual(sorted(job.result(timeout=15) for job in jobs), [0, 1])
        self.assertEqual(SnapshotRebuild.objects.count(), 1)
        clear_data(self.user)
        with patch.object(gaps, "_candidates", return_value={self.user.pk}):
            self.assertEqual(detect_snapshot_gaps(), 0)
        call_command("rebuild_snapshots")
        self.assertFalse(SnapshotRebuild.objects.exists())
        self.assertFalse(DailySnapshot.objects.exists())

    def test_ignore_unposted_orders_and_wrong_owner_channels(self) -> None:
        """An empty, future, voided or reservation-only ledger cannot generate history."""
        other = User.objects.create_user("other", email="other@example.test")
        Transaction.objects.create(
            user=other,
            asset=self.asset,
            channel=self.bank,
            trade_date=self.friday,
            venue="otc",
            type="buy",
            amount=400,
        )
        self.payment(self.friday, status="voided")
        self.payment(self.today)
        order = Transaction.objects.create(
            user=self.user,
            asset=self.asset,
            channel=self.bank,
            trade_date=self.friday,
            venue="otc",
            type="sell",
            shares=10,
        )
        self.assertEqual(detect_snapshot_gaps(), 0)
        self.assertFalse(SnapshotRebuild.objects.exists())
        with transaction.atomic():
            RedemptionReceipt.objects.create(
                transaction=order,
                confirm_date=self.monday,
                shares=5,
                amount=50,
                nav=10,
                net_proceeds=50,
                fx_rate=1,
                remainder="defer",
                client_request_id=uuid4(),
                result_version=order.updated_at,
                request_fingerprint="test",
            )
            Transaction.objects.filter(pk=order.pk).update(amount=50, nav=10, net_proceeds=50)
        self.assertEqual(first_posting_dates(self.tuesday), {self.user.pk: self.monday})

    def test_failed_payment_refund_and_quote_gap_are_not_missed_dates(self) -> None:
        """Failed subscriptions still have a payment. A missing NAV is repaired separately."""
        self.payment(self.friday, status="failed", failed_on=self.monday, confirmed_amount=0)
        self.payment(
            self.tuesday,
            status="confirmed",
            confirm_date=self.tuesday,
            shares=50,
            confirmed_amount=500,
            nav=10,
        )
        self.assertEqual(detect_snapshot_gaps(), 1)
        with patch("market_data.providers.sources.fund_prices", return_value={}) as prices:
            call_command("rebuild_snapshots")
            prices.assert_called_once()
        self.assertEqual(DailySnapshot.objects.get(date=self.friday).in_transit, 500)
        self.assertEqual(DailySnapshot.objects.get(date=self.monday).net_inflow, -500)
        self.assertEqual(DailySnapshot.objects.get(date=self.tuesday).missing_price, 1)
        self.assertEqual(detect_snapshot_gaps(), 0)

    def test_each_book_starts_at_its_own_first_effect_not_a_prior_empty_close(self) -> None:
        """An old empty snapshot may predate a complete book by years. Leave that gap alone."""
        self.payment(self.tuesday)
        for day in (self.friday - ONE_DAY, self.monday, self.tuesday):
            settle_day(self.user, day)
        other = User.objects.create_user("early", email="early@example.test")
        AssetPrice.objects.create(asset=self.asset, date=self.friday, price=10, kind="nav")
        Transaction.objects.create(
            user=other,
            asset=self.asset,
            channel=UserChannel.objects.create(user=other, name="银行"),
            trade_date=self.monday,
            effective_application_date=self.friday,
            confirm_date=self.friday,
            type="buy",
            venue="otc",
            status="confirmed",
            amount=50,
            shares=5,
            confirmed_amount=50,
        )
        self.assertEqual(detect_snapshot_gaps(), 1)
        job = SnapshotRebuild.objects.get()
        self.assertEqual((job.user_id, job.from_date), (other.pk, self.friday))
        call_command("rebuild_snapshots")
        self.assertEqual(other.snapshots.get(date=self.friday).remaining_cost, 50)
        self.assertEqual(self.user.snapshots.count(), 3)
        self.assertEqual(detect_snapshot_gaps(), 0)
