"""Background replay, manual repair and owner-lock behavior on real PostgreSQL books."""

from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import date, timedelta
from decimal import Decimal
from io import StringIO
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch
from uuid import uuid4

from django.contrib import admin
from django.contrib.auth.models import User
from django.core.management import call_command
from django.db import DataError, connections, transaction
from django.http import HttpRequest
from django.test import TransactionTestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from channels.models import UserChannel
from core.tests.clients import open_page
from data_management.services import clear_data
from market_data.models import Asset
from sips.models import SIPPlan
from snapshots import rebuilds, settlement
from snapshots.models import DailySnapshot, SnapshotRebuild
from snapshots.rebuilds import recalculate_range, run_rebuild
from snapshots.settlement import settle_day
from transactions.admin import TransactionAdmin
from transactions.models import Transaction


class SnapshotRebuildTests(TransactionTestCase):
    """Exercise the durable queue using real API writes, never direct receipt serialization."""

    tue = date(2026, 11, 17)
    wed = date(2026, 11, 18)
    thu = date(2026, 11, 19)
    fri = date(2026, 11, 20)

    def setUp(self) -> None:
        """The book initially has a gap on Thursday and no transactions."""
        self.through = self.enterContext(
            patch("snapshots.ranges.rebuild_through", return_value=self.fri)
        )
        self.owner = User.objects.create_user("auto", email="auto@example.test")
        open_page(self.client, self.owner)
        self.asset = Asset.objects.create(code="AUTO", name="自动重算")
        self.channel = UserChannel.objects.create(user=self.owner, name="银行")
        self.url = reverse("snapshots:rebuild-status")
        for day in (self.tue - timedelta(days=1), self.tue, self.wed, self.fri):
            settle_day(self.owner, day)

    def purchase(self, day: date, amount: int = 500) -> dict[str, Any]:
        """Enter a new payment whose booking affects cash in transit."""
        response = self.client.post(
            reverse("transactions:list"),
            {
                "asset_code": self.asset.code,
                "channel_id": self.channel.pk,
                "trade_date": str(day),
                "amount": amount,
                "type": "buy",
                "venue": "otc",
                "client_request_id": str(uuid4()),
            },
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 201, response.content)
        return response.json()

    def in_transit(self) -> list[Decimal]:
        """Read exactly the persisted dates, in settlement order."""
        return list(
            DailySnapshot.objects.filter(user=self.owner, date__gte=self.tue)
            .order_by("date")
            .values_list("in_transit", flat=True)
        )

    def test_changes_merge_and_rebuild_from_the_earliest_date_including_gaps(self) -> None:
        """A later trade date removes the old debit too. A bare DELETE still queues work."""
        with patch.object(rebuilds, "BATCH_SIZE", 1):
            self.purchase(self.thu, 200)
            self.assertEqual(SnapshotRebuild.objects.get().from_date, self.thu)
            entry = self.purchase(self.tue)
            self.assertEqual(SnapshotRebuild.objects.get().from_date, self.tue)
            call_command("rebuild_snapshots")
            self.assertEqual(self.in_transit(), [500, 500, 700, 700])
            url = reverse("transactions:detail", args=[entry["id"]])
            response = self.client.patch(
                url, {"trade_date": str(self.wed), "amount": 300}, content_type="application/json"
            )
            self.assertEqual(response.status_code, 200, response.content)
            self.assertEqual(SnapshotRebuild.objects.get().from_date, self.tue)
            call_command("rebuild_snapshots")
            self.assertEqual(self.in_transit(), [0, 300, 500, 500])
            self.client.patch(url, {"notes": "备注"}, content_type="application/json")
            self.assertFalse(SnapshotRebuild.objects.exists())
            self.assertEqual(self.client.delete(url).status_code, 204)
            self.assertEqual(SnapshotRebuild.objects.get().from_date, self.wed)
            call_command("rebuild_snapshots")
        self.assertEqual(self.in_transit(), [0, 0, 200, 200])
        self.assertEqual(DailySnapshot.objects.get(date=self.thu).net_inflow, 200)

    def test_earlier_posting_after_an_interrupted_batch(self) -> None:
        """A committed prefix survives a restart, but an older payment invalidates it."""
        self.purchase(self.wed)

        @contextmanager
        def interrupted(user: User) -> Iterator[None]:
            with settlement.range_transaction(user):
                yield
            raise InterruptedError

        with (
            patch.object(rebuilds, "BATCH_SIZE", 1),
            patch.object(rebuilds, "range_transaction", interrupted),
            self.assertRaises(InterruptedError),
        ):
            run_rebuild(self.owner.pk)
        self.assertEqual(self.in_transit(), [0, 500, 0])
        self.assertEqual(SnapshotRebuild.objects.get().from_date, self.thu)
        self.purchase(self.tue, 100)
        self.assertEqual(SnapshotRebuild.objects.get().from_date, self.tue)
        call_command("rebuild_snapshots")
        self.assertEqual(self.in_transit(), [100, 600, 600, 600])
        self.assertFalse(SnapshotRebuild.objects.exists())

    @override_settings(SNAPSHOT_REBUILD_ON_COMMIT=True)
    def test_thread_starts_after_commit_and_rollback_cancels_dispatch(self) -> None:
        """One real background connection handles a coalesced book after commit."""
        with (
            ThreadPoolExecutor(max_workers=1) as pool,
            patch.object(rebuilds, "_executor", pool),
            patch.object(pool, "submit", wraps=pool.submit) as submit,
        ):
            with transaction.atomic():
                self.purchase(self.tue)
                transaction.set_rollback(True)
            self.assertFalse(SnapshotRebuild.objects.exists())
            self.assertFalse(Transaction.objects.exists())
            with transaction.atomic():
                self.purchase(self.wed)
                self.purchase(self.tue, 100)
                submit.assert_not_called()
                self.assertEqual(self.in_transit(), [0, 0, 0])
            submit.assert_called_once()
        self.assertEqual(self.in_transit(), [100, 600, 600, 600])
        self.assertEqual(self.client.get(self.url).json()["status"], "idle")

    def test_worker_failure_is_visible_and_manual_repair_resumes_the_suffix(self) -> None:
        """A failed day preserves its old values and blocks later dates until repaired."""
        self.purchase(self.tue)
        write = settlement._write_snapshot

        def gated(
            user: User, day: date, previous: DailySnapshot | None, *, reprice_only: bool = False
        ) -> tuple[DailySnapshot, bool]:
            result = write(user, day, previous, reprice_only=reprice_only)
            if day == self.wed:
                raise DataError("internal SQL error")
            return result

        with patch.object(settlement, "_write_snapshot", gated):
            run_rebuild(self.owner.pk)
        self.assertEqual(self.in_transit(), [500, 0, 0])
        status = self.client.get(self.url).json()
        self.assertEqual(status["status"], "failed")
        self.assertIn("超出", status["error"])
        self.assertNotIn("SQL", status["error"])
        self.assertEqual(status["ranges"], [{"from_date": str(self.wed), "to_date": str(self.fri)}])
        call_command("rebuild_snapshots")
        self.assertEqual(self.in_transit(), [500, 0, 0])
        recalculate_range(self.owner, self.fri, self.fri)
        self.assertEqual(self.client.get(self.url).json(), status)
        recalculate_range(self.owner, self.wed, self.wed)
        self.assertEqual(self.client.get(self.url).json()["status"], "pending")
        self.assertEqual(SnapshotRebuild.objects.get().from_date, self.thu)
        run_rebuild(self.owner.pk)
        self.assertEqual(self.in_transit(), [500] * 4)
        self.assertFalse(SnapshotRebuild.objects.exists())

    def test_failed_missing_day_remains_repairable_and_resumes_existing_dates(self) -> None:
        """A failed Thursday must be repairable even before its first successful write."""
        self.purchase(self.wed)
        write = settlement._write_snapshot

        def fail_gap(
            user: User, day: date, previous: DailySnapshot | None, *, reprice_only: bool = False
        ) -> tuple[DailySnapshot, bool]:
            if day == self.thu:
                raise DataError
            return write(user, day, previous, reprice_only=reprice_only)

        with patch.object(settlement, "_write_snapshot", fail_gap):
            run_rebuild(self.owner.pk)
            state = self.client.get(self.url).json()
            self.assertEqual(state["status"], "failed")
            self.assertEqual(
                state["ranges"], [{"from_date": str(self.thu), "to_date": str(self.fri)}]
            )
            result = recalculate_range(self.owner, self.wed, self.fri)
        self.assertEqual(result["skipped"][0]["date"], self.thu)
        self.assertEqual(self.in_transit(), [0, 500, 0])
        self.assertEqual(SnapshotRebuild.objects.get().from_date, self.thu)
        call_command("rebuild_snapshots")
        self.assertEqual(self.in_transit(), [0, 500, 0])
        recalculate_range(self.owner, self.thu, self.thu)
        self.assertEqual(SnapshotRebuild.objects.get().from_date, self.fri)
        call_command("rebuild_snapshots")
        self.assertEqual(self.in_transit(), [0, 500, 500, 500])
        self.assertFalse(SnapshotRebuild.objects.exists())

    def test_worker_exception_and_a_new_edit(self) -> None:
        """An unexpected error is retained safely. A fresh debit edit requests a retry."""
        order = self.purchase(self.tue)
        with (
            patch.object(rebuilds, "recalculate_days", side_effect=RuntimeError("private input")),
            self.assertLogs("snapshots.rebuilds", "ERROR"),
        ):
            run_rebuild(self.owner.pk)
        status = self.client.get(self.url).json()
        self.assertEqual(status["status"], "failed")
        self.assertNotIn("private", status["error"])
        url = reverse("transactions:detail", args=[order["id"]])
        response = self.client.patch(url, {"amount": 250}, content_type="application/json")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.client.get(self.url).json()["status"], "pending")
        run_rebuild(self.owner.pk)
        self.assertEqual(self.in_transit(), [250] * 4)

    def test_daily_deduction_recovery_and_isolation(self) -> None:
        """An interrupted scheduler run also rebuilds a newly settled day but no other user."""
        other = User.objects.create_user("second", email="second@example.test")
        settle_day(other, self.tue)
        SIPPlan.objects.create(
            user=self.owner,
            channel=self.channel,
            asset=self.asset,
            amount=500,
            frequency="weekly",
            deduction_day=2,
            start_date=self.tue,
        )
        for _ in range(2):
            call_command("generate_sip_orders", "--date", str(self.tue), stdout=StringIO())
        self.assertEqual(Transaction.objects.count(), 1)
        SnapshotRebuild.objects.update(updated_at=timezone.now() - timedelta(minutes=5))
        self.assertEqual(self.client.get(self.url).json()["status"], "delayed")
        open_page(self.client, other)
        status = self.client.get(self.url).json()
        self.assertIsNotNone(status.pop("history_updated_at"))
        self.assertEqual(
            status,
            {"status": "idle", "ranges": [], "error": "", "settled_count": 1},
        )
        later = self.fri + timedelta(days=1)
        self.through.return_value = later
        settle_day(self.owner, later)
        call_command("rebuild_snapshots")
        self.assertEqual(self.in_transit(), [500] * 5)
        self.assertEqual(DailySnapshot.objects.get(user=other).in_transit, 0)
        self.assertEqual(DailySnapshot.objects.get(user=self.owner, date=later).daily_gain, 0)
        self.assertFalse(SnapshotRebuild.objects.exists())

    def test_duplicate_workers_and_late_dispatch_after_clear(self) -> None:
        """Two workers serialize each batch. A delayed worker cannot recreate a cleared book."""
        self.purchase(self.tue)

        def process() -> None:
            try:
                run_rebuild(self.owner.pk)
            finally:
                connections.close_all()

        with (
            patch.object(rebuilds, "BATCH_SIZE", 1),
            patch.object(settlement, "_write_snapshot", wraps=settlement._write_snapshot) as write,
            ThreadPoolExecutor(max_workers=2) as pool,
        ):
            tasks = [pool.submit(process) for _ in range(2)]
            for task in tasks:
                task.result(timeout=10)
            self.assertEqual(write.call_count, 4)
        self.assertEqual(self.in_transit(), [500] * 4)
        self.purchase(self.wed)
        self.assertEqual(clear_data(self.owner)["snapshot_rebuilds"], 1)
        run_rebuild(self.owner.pk)
        self.assertFalse(DailySnapshot.objects.exists())
        self.assertFalse(SnapshotRebuild.objects.exists())
        self.assertFalse(Transaction.objects.exists())

    def test_admin_moves_a_payment_then_removes_it(self) -> None:
        """A changed admin row must reverse its previous history before booking the new date."""
        self.purchase(self.tue)
        run_rebuild(self.owner.pk)
        row = Transaction.objects.get()
        row.trade_date = self.thu
        model_admin = TransactionAdmin(Transaction, admin.site)
        model_admin.save_model(
            HttpRequest(), row, SimpleNamespace(changed_data=["trade_date"]), change=True
        )
        self.assertEqual(SnapshotRebuild.objects.get().from_date, self.tue)
        run_rebuild(self.owner.pk)
        self.assertEqual(self.in_transit(), [0, 0, 500, 500])
        model_admin.delete_model(HttpRequest(), row)
        self.assertEqual(SnapshotRebuild.objects.get().from_date, self.thu)
        run_rebuild(self.owner.pk)
        self.assertEqual(self.in_transit(), [0] * 4)

    def test_admin_bulk_delete_rebuilds_each_book_from_its_first_removed_payment(self) -> None:
        """跨账本批量删除只按各自选中的交易确定重算起点。"""
        other = User.objects.create_user("other", email="other@example.test")
        other_channel = other.channels.create(name="银行")
        for channel, day in (
            (self.channel, self.tue),
            (self.channel, self.wed),
            (other_channel, self.thu),
            (self.channel, self.fri),
        ):
            Transaction.objects.create(
                user=channel.user,
                channel=channel,
                asset=self.asset,
                type="buy",
                venue="otc",
                trade_date=day,
                amount=500,
            )
        selected = Transaction.objects.filter(trade_date__gte=self.wed).order_by("-user_id")
        TransactionAdmin(Transaction, admin.site).delete_queryset(HttpRequest(), selected)
        self.assertEqual(Transaction.objects.get().trade_date, self.tue)
        self.assertEqual(
            dict(SnapshotRebuild.objects.values_list("user_id", "from_date")),
            {self.owner.pk: self.wed, other.pk: self.thu},
        )
