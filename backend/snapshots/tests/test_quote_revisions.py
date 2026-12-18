"""Real quote writes and calendar replays across users, dates and month boundaries."""

from datetime import date, datetime
from decimal import Decimal
from io import StringIO
from unittest.mock import patch

from django.contrib.auth.models import User
from django.core.management import call_command
from django.db import DataError, transaction
from django.test import TransactionTestCase, override_settings
from django.urls import reverse

from accounts.locks import locked_book
from analytics.services import performance
from channels.models import UserChannel
from core.tests.clients import open_page
from core.tests.concurrency import Gate
from data_management.services import clear_data
from market_data.calendar import ONE_DAY, SHANGHAI
from market_data.models import Asset, AssetPrice, AssetRule, FxRate
from market_data.providers import sources
from market_data.services.quotes import delete_manual_price, delete_manual_rate, store_quotes
from preferences.models import UserPreferences
from snapshots import rebuilds, settlement
from snapshots.models import DailySnapshot, SnapshotQuoteUse, SnapshotRebuild
from snapshots.rebuilds import queue_rebuild, recalculate_range, run_rebuild
from transactions.domain.ledger_writes import notify_ledger_change
from transactions.models import Transaction


@override_settings(SNAPSHOT_REBUILD_ON_COMMIT=False)
class QuoteHistoryCase(TransactionTestCase):
    """A Friday holding, its weekend carry and the next month's first close."""

    friday = date(2026, 11, 27)
    monday = date(2026, 11, 30)
    tuesday = date(2026, 12, 1)

    def setUp(self) -> None:
        """Use the real worker with external downloads turned off for these books."""
        self.clock = self.enterContext(
            patch(
                "django.utils.timezone.now", return_value=datetime(2026, 12, 2, 9, tzinfo=SHANGHAI)
            )
        )
        self.asset = Asset.objects.create(code="MONTH", type="index", name="跨月")
        self.price(self.friday, 10)
        self.price(self.monday, 11)
        self.price(self.tuesday, 12)
        self.owner = self.holding("first")
        open_page(self.client, self.owner)
        self.status_url = reverse("snapshots:rebuild-status")

    def price(self, day: date, value: int | str, kind: str = "nav") -> int:
        """Write a shared manual observation."""
        return store_quotes(
            prices=[
                AssetPrice(
                    asset=self.asset, date=day, kind=kind, price=Decimal(value), source="manual"
                )
            ]
        )

    def revise_separate_days(self) -> None:
        """Revise Friday and Tuesday in one batch, leaving Monday's NAV untouched."""
        changed = store_quotes(
            prices=[
                AssetPrice(asset=self.asset, kind="nav", date=day, price=value, source="manual")
                for day, value in [(self.tuesday, 14), (self.friday, 9)]
            ]
        )
        self.assertEqual(changed, 2)

    def holding(
        self,
        name: str,
        units: int = 100,
        *,
        asset: Asset | None = None,
        fx: int = 1,
        venue: str = "otc",
    ) -> User:
        """Book an actual purchase and settle all five days with a proper opening base."""
        user = User.objects.create_user(name, email=f"{name}@example.test")
        UserPreferences.objects.create(user=user, price_sync_enabled=False, fx_sync_enabled=False)
        channel = UserChannel.objects.create(user=user, name="银行", type="bank")
        with locked_book(user.pk):
            self.purchase(
                channel, asset or self.asset, self.friday, units=units, fx_rate=fx, venue=venue
            )
        run_rebuild(user.pk)
        self.assertFalse(SnapshotRebuild.objects.filter(user=user).exists())
        return user

    def purchase(
        self,
        channel: UserChannel,
        asset: Asset,
        day: date,
        *,
        units: int = 10,
        venue: str = "otc",
        **fields: int,
    ) -> None:
        """Post at ten per unit and notify the worker while holding the book lock."""
        Transaction.objects.create(
            user_id=channel.user_id,
            asset=asset,
            channel=channel,
            type="buy",
            venue=venue,
            trade_date=day,
            confirm_date=day if venue == "otc" else None,
            shares=units,
            amount=units * 10,
            confirmed_amount=units * 10 if venue == "otc" else None,
            nav=10,
            status="confirmed",
            **fields,
        )
        notify_ledger_change(channel.user_id, day)

    def gains(self, user: User) -> tuple[list[Decimal | None], list[Decimal | None]]:
        """Read the two days and the two monthly sums as the analytics endpoint does."""
        values = list(
            user.snapshots.filter(date__gte=self.monday)
            .order_by("date")
            .values_list("daily_gain", flat=True)
        )
        report = performance(user, "all", today=self.tuesday)
        return values, [m.gain for m in reversed(report.months)]


class QuoteRevisionTests(QuoteHistoryCase):
    """Verify the date selection, daily valuation, analytics and recovery paths."""

    def test_revision_updates_all_books_and_monthly_gains(self) -> None:
        """A single change repairs every holder and the following return, even across months."""
        peer = self.holding("second", 10)
        self.assertEqual(self.gains(self.owner), ([100, 100], [100, 100]))
        self.assertEqual(self.price(self.monday, "11.5"), 1)
        self.assertCountEqual(
            SnapshotRebuild.objects.values_list("user_id", flat=True), [self.owner.pk, peer.pk]
        )
        for user, expected in [(self.owner, [150, 50]), (peer, [15, 5])]:
            run_rebuild(user.pk)
            self.assertEqual(self.gains(user), (expected, expected))
        self.assertFalse(SnapshotRebuild.objects.exists())

    def test_manual_range_repairs_the_next_return(self) -> None:
        """A one-day request needs to correct December's basis without replaying its ledger."""
        AssetPrice.objects.filter(asset=self.asset, date=self.monday).update(price=Decimal("11.5"))
        result = recalculate_range(self.owner, self.monday, self.monday)
        self.assertEqual(result, {"total": 1, "recalculated": [self.monday], "skipped": []})
        self.assertEqual(self.gains(self.owner), ([150, 50], [150, 50]))

    def test_repricing_hidden_opening_does_not_add_a_calendar_day(self) -> None:
        """A first replay after a late edit can start with an invested opening reference."""
        self.owner.snapshots.all().delete()
        with locked_book(self.owner.pk):
            queue_rebuild(user_id=self.owner.pk, since=self.tuesday)
        run_rebuild(self.owner.pk)
        self.assertEqual(self.owner.snapshots.get(baseline_only=True).date, self.monday)
        self.price(self.monday, "11.5")
        run_rebuild(self.owner.pk)
        self.assertEqual(self.owner.snapshots.get(baseline_only=True).total_market_value, 1150)
        self.assertEqual(self.owner.snapshots.get(date=self.tuesday).daily_gain, 50)
        self.assertEqual(
            [row["date"] for row in self.client.get(reverse("snapshots:list")).json()],
            [str(self.tuesday)],
        )

    def test_delete_and_reinsert_friday_repairs_weekend_carry(self) -> None:
        """All dates until the next actual quote use Friday, including non-trading days."""
        delete_manual_price(asset=self.asset, kind="nav", date=self.friday)
        run_rebuild(self.owner.pk)
        for i in range(3):
            snap = DailySnapshot.objects.get(user=self.owner, date=self.friday + i * ONE_DAY)
            self.assertEqual(snap.missing_price, 1)
            self.assertTrue(snap.price_dependencies.exists())
        self.assertIsNone(self.owner.snapshots.get(date=self.monday).daily_gain)
        self.price(self.friday, "10.5")
        run_rebuild(self.owner.pk)
        self.assertEqual(self.owner.snapshots.get(date=self.monday).daily_gain, 50)
        self.assertFalse(SnapshotRebuild.objects.exists())

    def test_sparse_batch_and_status_exclude_intervening_and_unrelated_days(self) -> None:
        """The middle quote wins for Monday, which only needs its return basis refreshed."""
        self.assertEqual(self.price(self.monday, 11), 0)
        self.price(self.monday, 99, "close")
        self.price(self.monday, 99, "iopv")
        self.assertFalse(SnapshotRebuild.objects.exists())
        self.revise_separate_days()
        status = self.client.get(self.status_url).json()
        self.assertEqual(status["status"], "pending")
        self.assertEqual(
            status["ranges"],
            [
                {"from_date": str(self.friday), "to_date": str(self.monday - ONE_DAY)},
                {"from_date": str(self.tuesday), "to_date": str(self.tuesday)},
            ],
        )
        with patch.object(settlement, "_write_snapshot", wraps=settlement._write_snapshot) as write:
            run_rebuild(self.owner.pk)
        self.assertEqual(
            [call.args[1] for call in write.call_args_list],
            [self.friday, self.friday + ONE_DAY, self.monday - ONE_DAY, self.tuesday],
        )
        self.assertEqual(self.gains(self.owner), ([200, 300], [100, 300]))
        self.assertEqual(self.client.get(self.status_url).json()["status"], "idle")

    def test_new_observation_splits_the_interval_and_removal_uses_latest_predecessor(self) -> None:
        """New weekend observations supersede even a previously complete carry."""
        saturday = self.friday + ONE_DAY
        self.price(saturday, "10.5")
        self.assertEqual(
            SnapshotRebuild.objects.get().reprice_dates, [saturday, saturday + ONE_DAY]
        )
        run_rebuild(self.owner.pk)
        self.assertEqual(self.owner.snapshots.get(date=saturday).total_market_value, 1050)
        self.price(self.friday, 9)
        self.assertEqual(SnapshotRebuild.objects.get().reprice_dates, [self.friday])
        delete_manual_price(asset=self.asset, kind="nav", date=saturday)
        run_rebuild(self.owner.pk)
        self.assertEqual(self.owner.snapshots.get(date=saturday).total_market_value, 900)
        self.assertEqual(self.owner.snapshots.get(date=self.monday).daily_gain, 200)

    def test_intervening_opening_repriced_on_the_correct_date(self) -> None:
        """An imported position affects a later close's cash adjustment even across a gap."""
        self.owner.snapshots.all().delete()
        Transaction.objects.filter(user=self.owner).update(
            type="opening_balance", trade_date=self.monday, confirm_date=None, confirmed_amount=None
        )
        settlement.settle_day(self.owner, self.friday)
        settlement.settle_day(self.owner, self.tuesday)
        self.assertEqual(self.owner.snapshots.get(date=self.tuesday).daily_gain, 100)
        self.price(self.monday, "11.5")
        self.assertEqual(SnapshotRebuild.objects.get().reprice_dates, [self.tuesday])
        run_rebuild(self.owner.pk)
        self.assertFalse(self.owner.snapshots.filter(date=self.monday).exists())
        self.assertEqual(self.owner.snapshots.get(date=self.tuesday).daily_gain, 50)
        recalculate_range(self.owner, self.monday, self.monday)
        self.price(self.monday, "11.6")
        self.assertEqual(SnapshotRebuild.objects.get().reprice_dates, [self.monday])
        run_rebuild(self.owner.pk)
        self.assertEqual(self.owner.snapshots.get(date=self.tuesday).daily_gain, 40)

    def test_repair_promotes_marks_for_later_revisions(self) -> None:
        """Completing a gap must create a durable reference for the next correction."""
        delete_manual_price(asset=self.asset, kind="nav", date=self.monday)
        run_rebuild(self.owner.pk)
        snap = self.owner.snapshots.get(date=self.monday)
        self.assertTrue(snap.price_dependencies.exists())
        self.assertFalse(snap.quote_uses.exists())
        self.price(self.monday, 11)
        self.assertTrue(snap.quote_uses.exists())
        self.assertFalse(snap.price_dependencies.exists())
        self.assertFalse(SnapshotRebuild.objects.exists())
        self.price(self.monday, "11.5")
        run_rebuild(self.owner.pk)
        self.assertEqual(self.gains(self.owner), ([150, 50], [150, 50]))

    def foreign_book(self, *, missing_nav: bool = False) -> User:
        """Keep FX, foreign price and booked cost independent."""
        asset = Asset.objects.create(code="USD", type="index", name="美元", currency="USD")
        days = (self.friday, self.monday, self.tuesday)
        store_quotes(
            prices=[
                AssetPrice(asset=asset, kind="nav", date=d, price=i + 10)
                for i, d in enumerate(days)
                if d != self.monday or not missing_nav
            ],
            rates=[FxRate(base="USD", quote="CNY", date=d, rate=i + 7) for i, d in enumerate(days)],
        )
        return self.holding("foreign", 10, asset=asset, fx=6)

    def test_fx_revision_delete_and_refill_leave_the_booked_rate_alone(self) -> None:
        """Revalue USD exposure without changing the CNY book or rewriting cost."""
        foreign = self.foreign_book()

        def change(value: str, source: str = "auto") -> int:
            return store_quotes(
                rates=[
                    FxRate(
                        base="USD",
                        quote="CNY",
                        date=self.monday,
                        rate=Decimal(value),
                        source=source,
                    )
                ]
            )

        store_quotes(rates=[FxRate(base="USD", quote="JPY", date=self.monday, rate=150)])
        self.assertFalse(SnapshotRebuild.objects.exists())
        self.assertEqual(change("8.5"), 1)
        job = SnapshotRebuild.objects.get()
        self.assertEqual((job.user_id, job.reprice_dates), (foreign.pk, [self.monday]))
        run_rebuild(foreign.pk)
        snap = foreign.snapshots.get(date=self.monday)
        self.assertEqual((snap.total_market_value, snap.remaining_cost), (935, 600))
        self.assertEqual(self.gains(foreign)[0], [235, 145])
        change("9", "manual")
        self.assertEqual(change("7.5"), 0)
        run_rebuild(foreign.pk)
        self.assertEqual(self.gains(foreign)[0], [290, 90])
        delete_manual_rate(base="USD", quote="CNY", date=self.monday)
        run_rebuild(foreign.pk)
        snap.refresh_from_db()
        self.assertEqual(snap.total_market_value, 770)
        self.assertTrue(snap.fx_dependencies.exists())
        change("8")
        self.assertFalse(snap.fx_dependencies.exists())
        self.assertTrue(snap.quote_uses.exists())
        self.assertEqual(self.gains(foreign)[0], [180, 200])
        self.assertEqual(Transaction.objects.get(user=foreign).fx_rate, 6)
        self.assertFalse(SnapshotRebuild.objects.exists())

    def test_rate_revision_with_the_price_still_missing(self) -> None:
        """Do not freeze an outdated exact FX rate while waiting for the asset price."""
        foreign = self.foreign_book(missing_nav=True)
        asset = Transaction.objects.get(user=foreign).asset
        store_quotes(rates=[FxRate(base="USD", quote="CNY", date=self.monday, rate=9)])
        run_rebuild(foreign.pk)
        store_quotes(prices=[AssetPrice(asset=asset, kind="nav", date=self.monday, price=11)])
        run_rebuild(foreign.pk)
        self.assertEqual(self.gains(foreign)[0], [290, 90])

    def test_delayed_nav_is_not_overdue_when_the_fx_gap_closes(self) -> None:
        """A T+1 price still reprices both months when published after the FX repair."""
        foreign = self.foreign_book()
        asset = Transaction.objects.get(user=foreign).asset
        AssetRule.objects.create(
            asset=asset, effective_from=self.friday, nav_lag_days=1, announcement="T+1"
        )
        nav = AssetPrice(asset=asset, kind="nav", date=self.monday, price=11, source="manual")
        rate = FxRate(base="USD", quote="CNY", date=self.monday, rate=8, source="manual")
        self.assertEqual(store_quotes(prices=[nav], rates=[rate]), 0)
        delete_manual_price(asset=asset, kind="nav", date=self.monday)
        run_rebuild(foreign.pk)
        delete_manual_rate(base="USD", quote="CNY", date=self.monday)
        run_rebuild(foreign.pk)
        self.assertTrue(
            all(m.estimated for m in performance(foreign, "all", today=self.tuesday).months)
        )
        store_quotes(rates=[rate])
        run_rebuild(foreign.pk)
        snap = foreign.snapshots.get(date=self.monday)
        self.assertFalse(snap.price_dependencies.exists() or snap.fx_dependencies.exists())
        self.assertFalse(
            any(m.estimated for m in performance(foreign, "all", today=self.tuesday).months)
        )
        self.assertEqual(self.gains(foreign)[0], [100, 280])
        store_quotes(prices=[nav])
        run_rebuild(foreign.pk)
        self.assertEqual(self.gains(foreign)[0], [180, 200])
        self.assertFalse(SnapshotRebuild.objects.exists())

    def test_unrelated_gap_fill_rechecks_a_delayed_nav(self) -> None:
        """A complete fund, a T+1 NAV and an overdue NAV must all stay discoverable."""
        delayed = Asset.objects.create(code="LAG", name="延迟", type="index")
        due = Asset.objects.create(code="DUE", name="到期", type="index")
        AssetRule.objects.create(
            asset=delayed, effective_from=self.friday, nav_lag_days=1, announcement="T+1"
        )
        store_quotes(
            prices=[
                AssetPrice(asset=asset, date=day, kind="nav", price=price)
                for asset in (delayed, due)
                for day, price in [(self.friday, 10), (self.tuesday, 12)]
            ]
        )
        with locked_book(self.owner.pk):
            channel = UserChannel.objects.get(user=self.owner)
            self.purchase(channel, delayed, self.friday)
            self.purchase(channel, due, self.friday)
        run_rebuild(self.owner.pk)
        snap = self.owner.snapshots.get(date=self.monday)
        self.assertCountEqual(
            snap.quote_uses.values_list("asset_id", flat=True), [self.asset.pk, delayed.pk, due.pk]
        )
        self.assertCountEqual(
            snap.price_dependencies.values_list("asset_id", flat=True), [delayed.pk, due.pk]
        )
        self.assertEqual(snap.total_market_value, 1300)
        for asset, expected in [(due, 1310), (delayed, 1320)]:
            store_quotes(prices=[AssetPrice(asset=asset, kind="nav", date=self.monday, price=11)])
            self.assertEqual(SnapshotRebuild.objects.get().reprice_dates, [self.monday])
            run_rebuild(self.owner.pk)
            snap.refresh_from_db()
            self.assertEqual(snap.total_market_value, expected)
            self.assertEqual(snap.valuation_inputs, [])
            self.assertFalse(snap.price_dependencies.exists())
            self.assertFalse(
                any(m.estimated for m in performance(self.owner, "all", today=self.tuesday).months)
            )
        self.assertEqual(self.gains(self.owner), ([120, 120], [120, 120]))

    def test_sold_exchange_position_still_gets_the_close_revision(self) -> None:
        """Closing the position later must not erase its historical exposure."""
        self.price(self.friday, 10, "close")
        self.price(self.monday, 11, "close")
        self.price(self.tuesday, 12, "close")
        sold = self.holding("sold", venue="exchange")
        buy = Transaction.objects.get(user=sold)
        Transaction.objects.create(
            user=sold,
            asset=self.asset,
            channel=buy.channel,
            venue="exchange",
            type="sell",
            trade_date=self.tuesday,
            status="confirmed",
            shares=100,
            amount=1200,
            nav=12,
            net_proceeds=1200,
        )
        recalculate_range(sold, self.tuesday, self.tuesday)
        self.price(self.tuesday, 14, "close")
        self.assertFalse(SnapshotRebuild.objects.exists())
        self.price(self.monday, "11.5", "close")
        self.assertEqual(SnapshotRebuild.objects.get().user_id, sold.pk)
        run_rebuild(sold.pk)
        self.assertEqual(self.gains(sold), ([150, 50], [150, 50]))
        last = sold.snapshots.get(date=self.tuesday)
        self.assertEqual((last.total_market_value, last.realized_gain), (0, 200))
        self.assertFalse(last.quote_uses.exists())
        self.assertEqual(self.gains(self.owner)[0], [100, 100])

    def test_failed_batch_manual_overlap_and_periodic_worker(self) -> None:
        """A failure retains work, and a partial retry cannot lose another pending day."""
        self.price(self.monday, "11.5")
        self.price(self.tuesday, "13")
        with patch.object(settlement, "_write_snapshot", side_effect=DataError):
            run_rebuild(self.owner.pk)
        self.assertEqual(self.client.get(self.status_url).json()["status"], "failed")
        recalculate_range(self.owner, self.monday, self.monday)
        pending = SnapshotRebuild.objects.get()
        self.assertEqual(pending.error, "")
        self.assertEqual(pending.reprice_dates, [self.tuesday])
        call_command("rebuild_snapshots", stdout=StringIO())
        self.assertFalse(SnapshotRebuild.objects.exists())
        self.assertEqual(self.gains(self.owner), ([150, 150], [150, 150]))

    def test_revision_rollback_coalescing_and_clear(self) -> None:
        """Dispatch once per affected owner on commit, and never resurrect a cleared book."""
        other = self.holding("other")
        with (
            self.settings(SNAPSHOT_REBUILD_ON_COMMIT=True),
            patch.object(rebuilds._executor, "submit") as submit,
        ):
            with transaction.atomic():
                self.price(self.monday, 14)
                self.assertEqual(SnapshotRebuild.objects.count(), 2)
                submit.assert_not_called()
                transaction.set_rollback(True)
            submit.assert_not_called()
            self.assertFalse(SnapshotRebuild.objects.exists())
            self.assertEqual(AssetPrice.objects.get(asset=self.asset, date=self.monday).price, 11)
            with transaction.atomic():
                self.price(self.monday, 12)
                self.price(self.monday, "11.5")
                self.price(self.tuesday, "13")
                submit.assert_not_called()
            self.assertEqual([c.args[1] for c in submit.call_args_list], [self.owner.pk, other.pk])
        receipt = clear_data(self.owner)
        self.assertEqual(receipt["snapshot_quote_uses"], 5)
        self.assertFalse(SnapshotQuoteUse.objects.filter(snapshot__user=self.owner).exists())
        run_rebuild(self.owner.pk)
        run_rebuild(other.pk)
        self.assertFalse(self.owner.snapshots.exists())
        self.assertEqual(self.gains(other), ([150, 150], [150, 150]))
        self.assertFalse(SnapshotRebuild.objects.exists())

    def test_delete_with_price_sync_refills_only_after_replay(self) -> None:
        """The existing gap worker can replace a removed manual observation outside locks."""
        UserPreferences.objects.filter(user=self.owner).update(price_sync_enabled=True)

        def fetch(*_args: object) -> dict[date, Decimal]:
            self.assertFalse(transaction.get_connection().in_atomic_block)
            return {self.monday: Decimal("11.5")}

        with patch.object(sources, "fund_prices", side_effect=fetch) as provider:
            delete_manual_price(asset=self.asset, kind="nav", date=self.monday)
            provider.assert_not_called()
            run_rebuild(self.owner.pk)
            provider.assert_called_once()
        self.assertEqual(AssetPrice.objects.get(asset=self.asset, date=self.monday).source, "auto")
        self.assertEqual(self.gains(self.owner), ([150, 50], [150, 50]))
        self.assertFalse(SnapshotRebuild.objects.exists())


class QuoteRevisionRaceTests(QuoteHistoryCase):
    """Exercise real commits, the market guard and overlapping per-owner requests."""

    def test_after_commit_worker_rebuilds_all_holders(self) -> None:
        """Await the real single-thread executor, with no direct call to the worker."""
        other = self.holding("peer", 10)
        with self.settings(SNAPSHOT_REBUILD_ON_COMMIT=True):
            self.price(self.monday, "11.5")
            rebuilds._executor.submit(lambda: None).result(timeout=15)
        self.assertFalse(SnapshotRebuild.objects.exists())
        self.assertEqual(self.gains(self.owner), ([150, 50], [150, 50]))
        self.assertEqual(self.gains(other), ([15, 5], [15, 5]))

    def test_revision_during_replay_is_not_acknowledged_by_the_old_batch(self) -> None:
        """A second price arriving during the old batch must still cause a new valuation."""
        gate = Gate()
        self.price(self.monday, "11.2")

        def replay() -> None:
            with gate.sql('INSERT INTO "snapshots_snapshotquoteuse"'):
                run_rebuild(self.owner.pk)

        gate.race(replay, lambda: self.price(self.monday, "11.5"))
        self.assertEqual(SnapshotRebuild.objects.get().reprice_dates, [self.monday])
        run_rebuild(self.owner.pk)
        self.assertEqual(self.gains(self.owner), ([150, 50], [150, 50]))
        self.assertFalse(SnapshotRebuild.objects.exists())

    def test_replay_after_pending_revision_gets_the_latest_committed_price(self) -> None:
        """A waiting worker sees the whole sparse batch, including newly queued dates."""
        gate = Gate()
        self.price(self.tuesday, "12.2")
        self.assertEqual(SnapshotRebuild.objects.get().reprice_dates, [self.tuesday])

        def revise() -> None:
            with transaction.atomic():
                self.revise_separate_days()
                gate.stop()

        gate.race(revise, lambda: run_rebuild(self.owner.pk))
        self.assertEqual(self.gains(self.owner), ([200, 300], [100, 300]))
        self.assertFalse(SnapshotRebuild.objects.exists())

    def test_posting_and_shared_revision_merge_across_batch_boundaries(self) -> None:
        """The owner lock serializes a new ledger cursor and another book's shared price."""
        other = self.holding("other", 10)
        gate = Gate()

        def posting() -> None:
            with locked_book(other.pk) as user:
                Transaction.objects.create(
                    user=user,
                    asset=self.asset,
                    channel=UserChannel.objects.get(user=user),
                    type="buy",
                    venue="otc",
                    amount=25,
                    trade_date=self.tuesday,
                    status="pending",
                )
                notify_ledger_change(user.pk, self.tuesday)
                gate.stop()

        gate.race(posting, lambda: self.price(self.monday, "11.5"))
        job = SnapshotRebuild.objects.get(user=other)
        self.assertEqual((job.reprice_dates, job.from_date), ([self.monday], self.tuesday))
        with patch.object(rebuilds, "BATCH_SIZE", 1):
            call_command("rebuild_snapshots")
        self.assertEqual(other.snapshots.get(date=self.tuesday).in_transit, 25)
        self.assertEqual(self.gains(other), ([15, 5], [15, 5]))
        self.assertEqual(self.gains(self.owner), ([150, 50], [150, 50]))
        self.assertFalse(SnapshotRebuild.objects.exists())

    def test_quote_during_backfill_survives_old_download_acknowledgement(self) -> None:
        """The token covers the provider pass and must not erase a new quote job."""
        gate = Gate()
        UserPreferences.objects.filter(user=self.owner).update(price_sync_enabled=True)
        delete_manual_price(asset=self.asset, kind="nav", date=self.monday)

        def fetch(*_args: object) -> dict[date, Decimal]:
            gate.stop()
            return {self.monday: Decimal("11.5")}

        with patch.object(sources, "fund_prices", side_effect=fetch) as provider:
            gate.race(lambda: run_rebuild(self.owner.pk), lambda: self.price(self.tuesday, 13))
            provider.assert_called_once()
        self.assertFalse(SnapshotRebuild.objects.exists())
        self.assertEqual(self.gains(self.owner), ([150, 150], [150, 150]))

    def test_clear_while_shared_revision_commits(self) -> None:
        """A subsequent clear removes that owner's work without dropping a peer's update."""
        other = self.holding("other", 10)
        gate = Gate()

        def revise() -> None:
            with transaction.atomic():
                self.price(self.monday, "11.5")
                gate.stop()

        gate.race(revise, lambda: clear_data(self.owner))
        self.assertEqual(SnapshotRebuild.objects.get().user_id, other.pk)
        call_command("rebuild_snapshots")
        self.assertFalse(self.owner.snapshots.exists())
        self.assertEqual(self.gains(other), ([15, 5], [15, 5]))
        self.assertFalse(SnapshotRebuild.objects.exists())

    def test_later_ledger_edit_before_reprice_still_replays_every_date_once(self) -> None:
        """先登记行情修订，再补录一笔更早交易使 from_date 提前，每类日期各重算一次。"""
        self.price(self.tuesday, "13")
        job = SnapshotRebuild.objects.get()
        self.assertEqual((job.reprice_dates, job.from_date), ([self.tuesday], None))
        with locked_book(self.owner.pk):
            self.purchase(UserChannel.objects.get(user=self.owner), self.asset, self.monday)
        job.refresh_from_db()
        self.assertEqual((job.reprice_dates, job.from_date), ([self.tuesday], self.monday))
        with patch.object(settlement, "_write_snapshot", wraps=settlement._write_snapshot) as write:
            run_rebuild(self.owner.pk)
        self.assertEqual([c.args[1] for c in write.call_args_list], [self.monday, self.tuesday])
        self.assertEqual(self.gains(self.owner), ([110, 220], [110, 220]))
        self.assertFalse(SnapshotRebuild.objects.exists())

    def test_revisions_straddling_a_new_calendar_cursor(self) -> None:
        """A later calendar request absorbs overlapping revisions across batch boundaries."""
        self.price(self.friday, 9)
        self.price(self.monday, 12)
        self.price(self.tuesday, 13)
        with locked_book(self.owner.pk):
            queue_rebuild(user_id=self.owner.pk, since=self.monday)
        days = [self.friday + i * ONE_DAY for i in range(5)]
        job = SnapshotRebuild.objects.get()
        self.assertEqual((job.reprice_dates, job.from_date), (days, self.monday))
        with (
            patch.object(rebuilds, "BATCH_SIZE", 2),
            patch.object(settlement, "_write_snapshot", wraps=settlement._write_snapshot) as write,
        ):
            run_rebuild(self.owner.pk)
        self.assertEqual(
            [(c.args[1], c.kwargs["reprice_only"]) for c in write.call_args_list],
            [(day, day < self.monday) for day in days],
        )
        self.assertEqual(self.gains(self.owner), ([300, 100], [200, 100]))
        self.assertFalse(SnapshotRebuild.objects.exists())
