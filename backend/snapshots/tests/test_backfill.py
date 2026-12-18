"""Calendar backfill through real posting, settlement, valuation and reporting entry points."""

from datetime import date, datetime, time, timedelta
from typing import Any
from unittest.mock import patch
from uuid import uuid4

from django.contrib.auth.models import User
from django.test import TransactionTestCase
from django.urls import reverse
from django.utils import timezone

from channels.models import UserChannel
from core.tests.clients import open_page
from market_data.calendar import ONE_DAY, SHANGHAI
from market_data.models import Asset, AssetPrice
from market_data.services.quotes import store_quotes
from portfolio.domain.valuation import settlement_cutoff
from snapshots.models import DailySnapshot, SnapshotRebuild
from snapshots.rebuilds import run_rebuild
from snapshots.settlement import settle_day
from transactions.models import Transaction


class CalendarBackfillTests(TransactionTestCase):
    """An initially empty book at a known Shanghai cutoff, independent of the host date."""

    today = date(2026, 12, 2)
    yesterday = today - ONE_DAY
    monday = date(2026, 11, 30)
    friday = date(2026, 11, 27)

    def setUp(self) -> None:
        """Fix the clock just before close, leaving today's valuation unsettled."""
        self.clock = self.enterContext(
            patch(
                "django.utils.timezone.now",
                return_value=settlement_cutoff(self.today) - timedelta(seconds=1),
            )
        )
        self.owner = User.objects.create_user("calendar", email="calendar@example.test")
        open_page(self.client, self.owner)
        self.asset = Asset.objects.create(code="CAL", name="跨月基金", type="index")
        self.bank = UserChannel.objects.create(user=self.owner, name="银行")

    def buy(self, day: date, amount: int = 500) -> dict[str, Any]:
        """Post a payment without pre-creating any snapshots or prices."""
        response = self.client.post(
            reverse("transactions:list"),
            {
                "asset_code": self.asset.code,
                "channel_id": self.bank.pk,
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

    def history(self) -> list[dict[str, Any]]:
        """Read the same dates exposed to the owner."""
        return self.client.get(reverse("snapshots:list")).json()

    def report(self) -> dict[str, Any]:
        """Read all months so an erroneous extra baseline would be visible."""
        return self.client.get(reverse("analytics:performance"), {"range": "all"}).json()

    def test_empty_book_weekend_month_boundary_and_quote_repair(self) -> None:
        """Rebuild all days from Friday, then repair Monday's missing price without a rerun."""
        self.assertFalse(DailySnapshot.objects.exists())
        entry = self.buy(self.friday)
        self.assertEqual(
            entry["recalculate_ranges"],
            [{"from_date": str(self.friday), "to_date": str(self.yesterday)}],
        )
        result = self.client.post(
            reverse("transactions:confirm", args=[entry["id"]]),
            {"confirmed_amount": 400, "shares": 40, "nav": 10, "confirm_date": str(self.monday)},
            content_type="application/json",
        )
        self.assertEqual(result.status_code, 200, result.content)
        self.assertEqual(SnapshotRebuild.objects.get().from_date, self.friday)
        with (
            patch("snapshots.rebuilds.BATCH_SIZE", 2),
            patch("market_data.providers.sources.fund_prices", return_value={}) as prices,
        ):
            run_rebuild(self.owner.pk)
            prices.assert_called_once()
            self.assertTrue({self.monday, self.yesterday} <= prices.call_args.args[2])
        self.assertFalse(SnapshotRebuild.objects.exists())
        rows = self.history()
        dates = [str(self.friday + i * ONE_DAY) for i in range(5)]
        self.assertEqual([row["date"] for row in rows], dates)
        self.assertEqual([row["in_transit"] for row in rows], ["500.00"] * 3 + ["0.00"] * 2)
        self.assertEqual([row["daily_gain"] for row in rows[:3]], ["0.00"] * 3)
        self.assertEqual([row["missing_price"] for row in rows], [0, 0, 0, 1, 1])
        self.assertEqual([row["gain"] for row in self.report()["months"]], [None, None])
        self.assertEqual(DailySnapshot.objects.get(baseline_only=True).date, self.friday - ONE_DAY)
        store_quotes(
            prices=[
                AssetPrice(asset=self.asset, date=self.monday, kind="nav", price=11),
                AssetPrice(asset=self.asset, date=self.yesterday, kind="nav", price=12),
            ]
        )
        report = self.report()
        self.assertEqual([point["date"] for point in report["points"]], dates)
        self.assertEqual([row["gain"] for row in report["months"]], ["40.00", "40.00"])
        self.assertEqual([row["unavailable_days"] for row in report["months"]], [0, 0])
        self.assertEqual(report["points"][-1]["holding_gain"], "80.00")
        self.assertEqual(self.history()[-1]["remaining_cost"], "400.00")
        self.assertEqual(self.history()[-1]["total_market_value"], "480.00")

    def test_prior_reference_becomes_an_ordinary_close_when_backdated_again(self) -> None:
        """Moving the first payment back must preserve existing keys and expose its real day."""
        self.buy(self.yesterday)
        run_rebuild(self.owner.pk)
        base = DailySnapshot.objects.get(baseline_only=True)
        self.assertEqual(base.date, self.monday)
        self.assertEqual([row["start"] for row in self.report()["months"]], [str(self.yesterday)])
        self.buy(self.monday, 200)
        run_rebuild(self.owner.pk)
        base.refresh_from_db()
        self.assertFalse(base.baseline_only)
        self.assertEqual(base.in_transit, 200)
        self.assertEqual(DailySnapshot.objects.get(baseline_only=True).date, self.monday - ONE_DAY)
        self.assertEqual([row["in_transit"] for row in self.history()], ["200.00", "700.00"])
        self.assertEqual([row["gain"] for row in self.report()["months"]], ["0.00", "0.00"])

    def test_full_leap_year_and_next_close_survive_the_manual_range_limit(self) -> None:
        """The worker crosses both the 30-day commit and the 365-day recovery boundaries."""
        start = date(2024, 1, 1)
        end = date(2025, 1, 1)
        self.clock.return_value = settlement_cutoff(end)
        entry = self.buy(start)
        status = self.client.get(reverse("snapshots:rebuild-status")).json()
        self.assertEqual(status["ranges"], entry["recalculate_ranges"])
        self.assertEqual(
            status["ranges"],
            [
                {"from_date": "2024-01-01", "to_date": "2024-12-30"},
                {"from_date": "2024-12-31", "to_date": "2025-01-01"},
            ],
        )
        run_rebuild(self.owner.pk)
        rows = self.history()
        self.assertEqual(
            [row["date"] for row in rows], [str(start + i * ONE_DAY) for i in range(367)]
        )
        self.assertEqual({row["in_transit"] for row in rows}, {"500.00"})
        self.assertEqual({row["daily_gain"] for row in rows}, {"0.00"})
        self.assertEqual([row["gain"] for row in self.report()["months"]], ["0.00"] * 13)
        self.assertFalse(SnapshotRebuild.objects.exists())

    def test_missing_base_uses_actual_ledger_and_leaves_existing_history_intact(self) -> None:
        """A missing predecessor may already contain assets or cash in transit."""
        Transaction.objects.create(
            user=self.owner,
            asset=self.asset,
            channel=self.bank,
            type="buy",
            venue="otc",
            trade_date=self.friday,
            amount=250,
        )
        settle_day(self.owner, self.friday)
        original = DailySnapshot.objects.get()
        self.buy(self.yesterday, 100)
        run_rebuild(self.owner.pk)
        self.assertEqual(DailySnapshot.objects.get(date=self.monday).in_transit, 250)
        first = DailySnapshot.objects.get(date=self.yesterday)
        self.assertEqual((first.in_transit, first.net_inflow, first.daily_gain), (350, 100, 0))
        self.assertEqual(DailySnapshot.objects.get(pk=original.pk).in_transit, 250)
        self.assertFalse(DailySnapshot.objects.filter(date=self.friday + ONE_DAY).exists())

    @timezone.override("Pacific/Kiritimati")
    def test_shanghai_deadline_does_not_create_an_early_preview(self) -> None:
        """The latest due date advances at 23:50 in Shanghai even across time zones."""
        early = self.buy(self.today)
        self.assertEqual(early["recalculate_ranges"], [])
        self.assertFalse(SnapshotRebuild.objects.exists())
        self.assertFalse(DailySnapshot.objects.exists())
        self.clock.return_value = settlement_cutoff(self.today)
        result = self.buy(self.today, 100)
        self.assertEqual(
            result["recalculate_ranges"],
            [{"from_date": str(self.today), "to_date": str(self.today)}],
        )
        run_rebuild(self.owner.pk)
        close = DailySnapshot.objects.get(date=self.today)
        self.assertFalse(close.pending_close)
        self.assertEqual((close.in_transit, close.daily_gain), (600, 0))
        self.assertFalse(settle_day(self.owner, self.today))

    def test_existing_preview_is_refreshed_and_finalizes_once(self) -> None:
        """Rebuild a previously requested preview while excluding it from settled reports."""
        self.clock.return_value = datetime.combine(self.today, time(10), tzinfo=SHANGHAI)
        self.assertTrue(settle_day(self.owner, self.today))
        payment = self.buy(self.yesterday)
        self.assertEqual(payment["recalculate_ranges"][0]["to_date"], str(self.today))
        run_rebuild(self.owner.pk)
        preview = DailySnapshot.objects.get(date=self.today)
        self.assertTrue(preview.pending_close)
        self.assertEqual(preview.in_transit, 500)
        self.assertEqual([row["date"] for row in self.report()["points"]], [str(self.yesterday)])
        self.clock.return_value = settlement_cutoff(self.today)
        self.assertTrue(settle_day(self.owner, self.today))
        self.assertFalse(settle_day(self.owner, self.today))
        self.assertEqual(len(self.report()["points"]), 2)
