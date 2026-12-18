"""Daily valuations and quote-driven snapshot repair with PostgreSQL transaction boundaries."""

from datetime import date, datetime, timedelta
from decimal import Decimal
from io import StringIO
from itertools import permutations, product
from unittest.mock import patch

from django.contrib.auth.models import User
from django.core.management import call_command
from django.db import transaction
from django.test import TestCase
from django.urls import reverse

from channels.models import UserChannel
from core.tests.clients import open_page
from market_data.calendar import SHANGHAI
from market_data.models import Asset, AssetPrice, AssetRule, FxRate
from market_data.services.quotes import store_quotes
from portfolio.domain.position import calculate_positions
from snapshots.models import DailySnapshot
from snapshots.settlement import settle_day
from transactions.models import Transaction


class SnapshotQuoteTests(TestCase):
    """100 units at Friday's NAV of ten, followed by delayed and out-of-order quotes."""

    friday = date(2026, 11, 20)
    monday = date(2026, 11, 23)
    tuesday = date(2026, 11, 24)
    wednesday = date(2026, 11, 25)

    def setUp(self) -> None:
        """Create the base ledger and authenticate for normal read endpoints."""
        self.user = User.objects.create_user("daily", email="daily@example.test")
        self.asset = Asset.objects.create(code="daily", type="index")
        channel = UserChannel.objects.create(user=self.user, name="测试", type="bank")
        Transaction.objects.create(
            user=self.user,
            asset=self.asset,
            channel=channel,
            type="buy",
            status="confirmed",
            venue="otc",
            trade_date=self.friday,
            confirm_date=self.friday,
            confirmed_amount=1000,
            amount=1000,
            shares=100,
        )
        open_page(self.client, self.user)
        store_quotes(prices=[self.price(self.friday, 10)])

    def price(self, day: date, value: int | Decimal, *, source: str = "auto") -> AssetPrice:
        """An incoming source observation, before database insertion."""
        return AssetPrice(
            asset=self.asset, kind="nav", date=day, price=Decimal(value), source=source
        )

    def snap(self, day: date) -> DailySnapshot:
        """Get the already persisted result."""
        return DailySnapshot.objects.get(user=self.user, date=day)

    def test_weekend_two_provisional_marks_then_missing(self) -> None:
        """All three reads agree about old NAV and the third missed release."""
        settle_day(self.user, self.friday)
        for offset in range(1, 6):
            day = self.friday + timedelta(days=offset)
            settle_day(self.user, day)
            snap = self.snap(day)
            gaps = list(
                snap.price_dependencies.filter(scope="valuation").values_list("date", flat=True)
            )
            expected = [d for d in (self.monday, self.tuesday, self.wednesday) if d <= day]
            self.assertEqual(sorted(gaps), expected)
            missing = day == self.wednesday
            self.assertEqual(
                (snap.missing_price, snap.total_market_value),
                (int(missing), 0 if missing else 1000),
            )
            with patch("django.utils.timezone.localdate", return_value=day):
                summary = self.client.get(reverse("portfolio:summary")).json()
                detail = self.client.get(
                    reverse("portfolio:asset-detail", args=[self.asset.code])
                ).json()
            self.assertEqual(summary["price_missing"], int(missing))
            self.assertEqual(summary["cost_basis"], "1000.00")
            self.assertEqual(
                detail["holdings"][0]["price_date"], None if missing else str(self.friday)
            )
            self.assertEqual(snap.daily_gain, None if missing else 0)
        store_quotes(
            prices=[
                self.price(self.wednesday, 13),
                self.price(self.monday, 11),
                self.price(self.tuesday, 12),
            ]
        )
        for i, day in enumerate((self.monday, self.tuesday, self.wednesday), start=1):
            snap = self.snap(day)
            self.assertEqual((snap.total_market_value, snap.daily_gain), (1000 + i * 100, 100))
            self.assertFalse(snap.price_dependencies.exists())

    def check_batch(self, *, batch: bool) -> None:
        """Fill two zero-missing-count estimates; preserve unrelated complete snapshots."""
        thursday = self.wednesday + timedelta(days=1)
        store_quotes(prices=[self.price(self.wednesday, 13), self.price(thursday, 14)])
        for d in (self.friday, self.monday, self.tuesday, self.wednesday, thursday):
            settle_day(self.user, d)
        other = User.objects.create_user("other", email="other@example.test")
        settle_day(other, self.monday)
        # Complete valuations wait for the worker. Only provisional marks change synchronously.
        store_quotes(prices=[self.price(thursday, 99, source="manual")])
        before = DailySnapshot.objects.get(user=other).total_market_value
        quotes = [self.price(self.tuesday, 12), self.price(self.monday, 11, source="manual")]
        if batch:
            store_quotes(prices=quotes)
        else:
            store_quotes(prices=quotes[:1])
            store_quotes(prices=quotes[1:])
        store_quotes(prices=[self.price(self.monday, 99)])
        for i, day in enumerate((self.monday, self.tuesday, self.wednesday, thursday), start=1):
            snap = self.snap(day)
            self.assertEqual((snap.total_market_value, snap.daily_gain), (1000 + 100 * i, 100))
            self.assertEqual(
                snap.daily_gain_pct, (Decimal(10000) / (900 + 100 * i)).quantize(Decimal(".0001"))
            )
            self.assertFalse(snap.price_dependencies.exists())
        self.assertEqual(DailySnapshot.objects.get(user=other).total_market_value, before)
        self.assertEqual(
            AssetPrice.objects.get(asset=self.asset, kind="nav", date=self.monday).price, 11
        )

    def test_reverse_arrival(self) -> None:
        """Repair the immediately following baseline when Tuesday arrives before Monday."""
        self.check_batch(batch=False)

    def test_whole_batch(self) -> None:
        """Repair a batch in valuation date order regardless of feed order."""
        self.check_batch(batch=True)

    def test_fx_and_atomic_retry(self) -> None:
        """An earlier FX sample resolves later USD gaps, including baseline dependencies."""
        self.asset.currency = "USD"
        self.asset.save()
        for day in (self.friday, self.monday):
            settle_day(self.user, day)
            self.assertEqual(self.snap(day).missing_fx, 1)
        quote = FxRate(base="USD", quote="CNY", date=self.friday, rate=Decimal(7), source="manual")
        with (
            patch("snapshots.repairs.save_gaps", side_effect=RuntimeError("retry")),
            self.assertRaises(RuntimeError),
        ):
            store_quotes(rates=[quote])
        self.assertFalse(FxRate.objects.exists())
        self.assertTrue(self.snap(self.friday).fx_dependencies.exists())
        store_quotes(rates=[quote])
        snap = self.snap(self.monday)
        self.assertEqual((snap.total_market_value, snap.daily_gain, snap.missing_fx), (7000, 0, 0))
        # Friday is now complete. Monday still tracks the nearer rate it originally lacked.
        self.assertFalse(self.snap(self.friday).fx_dependencies.exists())
        self.assertTrue(snap.fx_dependencies.filter(date=self.monday, scope="valuation").exists())
        self.assertTrue(snap.price_dependencies.exists())

    def test_qdii_delay_and_product_holiday(self) -> None:
        """A US-market QDII skips Thanksgiving and counts NAV lag separately from close."""
        self.asset.market = "US"
        self.asset.type = "qdii"
        self.asset.save()
        AssetRule.objects.create(
            asset=self.asset,
            effective_from=self.friday,
            announcement="测试公告",
            nav_calendar="US",
            nav_lag_days=2,
            close_calendar="US",
            close_lag_days=0,
        )
        thanksgiving = date(2026, 11, 26)
        store_quotes(prices=[self.price(self.tuesday, 11)])
        for day in (self.wednesday, thanksgiving, thanksgiving + timedelta(days=1)):
            settle_day(self.user, day)
            self.assertEqual(self.snap(day).total_market_value, 1100)
            self.assertFalse(self.snap(day).price_dependencies.exists())
        rows, totals = calculate_positions(self.user, date(2026, 11, 30))
        self.assertEqual(rows[0].price_date, str(self.tuesday))
        self.assertFalse(
            totals.valuation_gaps.prices
        )  # At 23:50 Shanghai, NY Monday is still open.
        after_close = datetime(2026, 12, 1, 5, tzinfo=SHANGHAI)
        _, totals = calculate_positions(self.user, as_of=after_close)
        self.assertEqual(
            totals.valuation_gaps.prices,
            {
                (self.asset.pk, "nav", d)
                for d in (
                    self.wednesday,
                    date(2026, 11, 27),
                    date(2026, 11, 30),
                    after_close.date(),
                )
            },
        )

    def test_liquidated_holding_keeps_its_last_applicable_price(self) -> None:
        """Stop expecting new disclosures after liquidation, without lookahead or kind swaps."""
        self.asset.status = Asset.Status.LIQUIDATED
        self.asset.save(update_fields=["status"])
        tomorrow = self.wednesday + timedelta(days=1)
        store_quotes(
            prices=[
                self.price(tomorrow, 15),
                AssetPrice(asset=self.asset, date=self.wednesday, kind="close", price=20),
            ]
        )
        with patch(
            "django.utils.timezone.now",
            return_value=datetime(2026, 11, 25, 23, 50, tzinfo=SHANGHAI),
        ):
            summary = self.client.get(reverse("portfolio:summary")).json()
            self.assertEqual(
                (summary["total_market_value"], summary["price_missing"]), ("1000.00", 0)
            )
            detail = self.client.get(
                reverse("portfolio:asset-detail", args=[self.asset.code])
            ).json()
            self.assertEqual(detail["holdings"][0]["price_date"], str(self.friday))
            settle_day(self.user, self.wednesday)
            snap = self.snap(self.wednesday)
            self.assertEqual((snap.total_market_value, snap.missing_price), (1000, 0))
            self.assertFalse(snap.price_dependencies.exists())
            self.asset.prices.filter(date=self.friday).delete()
            rows, totals = calculate_positions(self.user, self.wednesday)
            self.assertIsNone(rows[0].market_value)
            self.assertEqual(totals.missing_price, 1)

    def test_stored_series_and_command(self) -> None:
        """A read-only closed interval retains null days, is ordered, and never leaks users."""
        other = User.objects.create_user("other", email="other@example.test")
        for d in (self.friday, self.monday, self.wednesday):
            settle_day(self.user, d)
        for _ in range(2):
            call_command("settle_snapshot", date=self.wednesday, stdout=StringIO())
        self.assertEqual(DailySnapshot.objects.filter(user=other).count(), 1)
        url = reverse("snapshots:list")
        rows = self.client.get(url, {"from": str(self.monday), "to": str(self.wednesday)}).json()
        self.assertEqual([r["date"] for r in rows], [str(self.monday), str(self.wednesday)])
        self.assertIsNone(rows[-1]["daily_gain"])
        self.assertIn("缺价格", rows[-1]["daily_gain_reason"])
        self.assertEqual(self.client.get(url, {"from": "bad"}).status_code, 400)
        self.assertEqual(
            self.client.get(url, {"from": str(self.wednesday), "to": str(self.monday)}).status_code,
            400,
        )
        self.assertEqual(DailySnapshot.objects.filter(user=self.user).count(), 3)
        self.client.logout()
        self.assertIn(self.client.get(url).status_code, (401, 403))

    def test_calendar_fallback(self) -> None:
        """The API explicitly reports weekday fallback when Chinese holiday data expires."""
        with patch("django.utils.timezone.localdate", return_value=date(2099, 1, 5)):
            self.assertIs(
                self.client.get(reverse("portfolio:summary")).json()["calendar_expired"], True
            )

    def test_newer_early_release_resolves_unvalued_qdii(self) -> None:
        """An unvalued QDII can receive a usable quote before its ordinary due date."""
        AssetRule.objects.create(
            asset=self.asset, effective_from=self.friday, announcement="公告", nav_lag_days=2
        )
        AssetPrice.objects.filter(asset=self.asset).delete()
        settle_day(self.user, self.monday)
        self.assertEqual(self.snap(self.monday).missing_price, 1)
        store_quotes(prices=[self.price(self.monday, 11)])
        snap = self.snap(self.monday)
        self.assertEqual((snap.missing_price, snap.total_market_value), (0, 1100))

    def check_frozen_successor(self, *, missing_base: bool) -> None:
        """A repaired predecessor cannot change the successor's complete imported position."""
        other = Asset.objects.create(code="opening", type="index")
        channel = UserChannel.objects.get(user=self.user)
        Transaction.objects.create(
            user=self.user,
            asset=other,
            channel=channel,
            type="opening_balance",
            status="confirmed",
            venue="otc",
            trade_date=self.tuesday,
            amount=30,
            shares=10,
        )
        if missing_base:
            AssetPrice.objects.filter(asset=self.asset).delete()
        store_quotes(
            prices=[
                self.price(self.tuesday, 12),
                AssetPrice(asset=other, kind="nav", date=self.tuesday, price=Decimal(3)),
            ]
        )
        for d in (self.friday, self.monday, self.tuesday):
            settle_day(self.user, d)
        expected = None if missing_base else Decimal(200)
        self.assertEqual(self.snap(self.tuesday).daily_gain, expected)
        store_quotes(
            prices=[AssetPrice(asset=other, kind="nav", date=self.tuesday, price=Decimal(8))]
        )
        Transaction.objects.create(
            user=self.user,
            asset=other,
            channel=channel,
            type="cash_dividend",
            status="confirmed",
            venue="otc",
            trade_date=self.tuesday,
            amount=75,
            shares=0,
        )
        store_quotes(prices=[self.price(self.monday, 11)])
        snap = self.snap(self.tuesday)
        self.assertEqual(
            (snap.total_market_value, snap.daily_gain, snap.daily_gain_pct),
            (1230, 100, Decimal("9.0909")),
        )

    def test_frozen_return(self) -> None:
        """Repair a provisional prior valuation with an existing numeric return."""
        self.check_frozen_successor(missing_base=False)

    def test_frozen_return_from_incomplete_prior_day(self) -> None:
        """Frozen movements survive even when the earlier return could not be calculated."""
        self.check_frozen_successor(missing_base=True)

    def check_late_nav(self, *, order: str) -> None:
        """Repair previously provisional dates even if the next quote arrives early."""
        AssetRule.objects.create(
            asset=self.asset,
            effective_from=self.friday,
            announcement="次一开放日披露",
            nav_lag_days=1,
        )
        for d in (self.friday, self.monday, self.tuesday):
            settle_day(self.user, d)
        self.assertFalse(self.snap(self.monday).price_dependencies.exists())
        incoming = [self.price(self.monday, 11), self.price(self.tuesday, 12)]
        if order == "batch":
            store_quotes(prices=incoming)
        else:
            for price in incoming if order == "forward" else reversed(incoming):
                store_quotes(prices=[price])
        self.assertEqual(self.snap(self.monday).total_market_value, 1000)
        tue = self.snap(self.tuesday)
        self.assertEqual((tue.total_market_value, tue.daily_gain), (1200, 200))
        self.assertFalse(tue.price_dependencies.exists())

    def test_disclosure_lag_forward(self) -> None:
        """Earliest disclosure arrives first."""
        self.check_late_nav(order="forward")

    def test_disclosure_lag_reverse(self) -> None:
        """Latest disclosure arrives first."""
        self.check_late_nav(order="reverse")

    def test_disclosure_lag_batch(self) -> None:
        """Both disclosures in one atomic batch."""
        self.check_late_nav(order="batch")

    def check_missing_fx(self, *, order: str) -> None:
        """Two historical rates repairing an initial hole converge to the most recent."""
        self.asset.currency = "USD"
        self.asset.save()
        for d in (self.friday, self.monday):
            settle_day(self.user, d)
        rates = [
            FxRate(base="USD", quote="CNY", date=self.friday - timedelta(days=n), rate=Decimal(v))
            for n, v in ((2, 7), (1, 8))
        ]
        if order == "batch":
            store_quotes(rates=rates)
        else:
            for rate in rates if order == "forward" else reversed(rates):
                store_quotes(rates=[rate])
        for d in (self.friday, self.monday):
            self.assertEqual(self.snap(d).total_market_value, 8000)

    def test_missing_fx_forward(self) -> None:
        """Repair the missing rate in chronological order."""
        self.check_missing_fx(order="forward")

    def test_missing_fx_reverse(self) -> None:
        """Repair the missing rate in reverse chronological order."""
        self.check_missing_fx(order="reverse")

    def test_missing_fx_batch(self) -> None:
        """Repair the missing rate in a batch."""
        self.check_missing_fx(order="batch")

    def test_insert_snapshot_repairs_next_baseline(self) -> None:
        """An inserted estimate becomes the next day's frozen baseline and repair dependency."""
        store_quotes(prices=[self.price(self.tuesday, 12)])
        settle_day(self.user, self.friday)
        settle_day(self.user, self.tuesday)
        settle_day(self.user, self.monday)
        self.assertTrue(
            self.snap(self.tuesday)
            .price_dependencies.filter(scope="baseline", date=self.monday)
            .exists()
        )
        store_quotes(prices=[self.price(self.monday, 11)])
        for d in (self.monday, self.tuesday):
            self.assertEqual(self.snap(d).daily_gain, 100)
            self.assertFalse(self.snap(d).price_dependencies.exists())

    def test_insert_already_priced_snapshot(self) -> None:
        """Insert a completely priced Monday after Tuesday has already been settled."""
        store_quotes(prices=[self.price(self.monday, 11), self.price(self.tuesday, 12)])
        for d in (self.friday, self.tuesday, self.monday):
            settle_day(self.user, d)
        self.assertEqual(
            (self.snap(self.monday).daily_gain, self.snap(self.tuesday).daily_gain), (100, 100)
        )

    def test_mixed_provisional_marks_converge(self) -> None:
        """A due CN NAV, a foreign T+1 NAV and an FX quote on the same provisional ledger."""
        foreign = Asset.objects.create(code="delay", type="qdii", currency="USD")
        channel = UserChannel.objects.get(user=self.user)
        Transaction.objects.create(
            user=self.user,
            asset=foreign,
            channel=channel,
            trade_date=self.friday,
            confirm_date=self.friday,
            confirmed_amount=1000,
            type="buy",
            status="confirmed",
            venue="otc",
            shares=100,
            amount=1000,
            fx_rate=7,
        )
        AssetRule.objects.create(
            asset=foreign, effective_from=self.friday, announcement="T+1", nav_lag_days=1
        )
        store_quotes(
            prices=[AssetPrice(asset=foreign, date=self.friday, kind="nav", price=10)],
            rates=[FxRate(base="USD", quote="CNY", date=self.friday, rate=7)],
        )
        for d in (self.friday, self.monday):
            settle_day(self.user, d)
        for ordering in [*permutations(("domestic", "foreign", "fx")), ("batch",)]:
            with self.subTest(ordering=ordering), transaction.atomic():
                domestic = self.price(self.monday, 11)
                nav = AssetPrice(asset=foreign, date=self.monday, kind="nav", price=12)
                fx = FxRate(base="USD", quote="CNY", date=self.monday, rate=8)
                for step in ordering:
                    if step == "batch":
                        store_quotes(prices=[nav, domestic], rates=[fx])
                    elif step == "fx":
                        store_quotes(rates=[fx])
                    else:
                        store_quotes(prices=[domestic if step == "domestic" else nav])
                snap = self.snap(self.monday)
                self.assertEqual(
                    (snap.total_market_value, snap.daily_gain, snap.remaining_cost),
                    (10700, 2700, 8000),
                )
                self.assertFalse(snap.price_dependencies.exists() or snap.fx_dependencies.exists())
                transaction.set_rollback(True)

    def test_noop_quotes_and_later_ledger_edits(self) -> None:
        """Duplicates, a shadowed automatic rate and a real later fix never replay new trades."""
        self.asset.currency = "USD"
        self.asset.save()
        store_quotes(prices=[self.price(self.monday, 11, source="manual")])
        for d in (self.friday, self.monday):
            settle_day(self.user, d)
        store_quotes(
            rates=[FxRate(base="USD", quote="CNY", date=self.friday, rate=7, source="manual")]
        )
        channel = UserChannel.objects.get(user=self.user)
        Transaction.objects.create(
            user=self.user,
            asset=self.asset,
            channel=channel,
            trade_date=self.monday,
            type="cash_dividend",
            status="confirmed",
            venue="otc",
            shares=0,
            amount=75,
            fx_rate=1,
        )
        with patch(
            "snapshots.repairs.refresh_return",
            side_effect=AssertionError("no-op retriggered"),
        ):
            store_quotes(
                rates=[FxRate(base="USD", quote="CNY", date=self.friday, rate=7, source="manual")]
            )
            store_quotes(
                prices=[self.price(self.monday, 99)],
                rates=[FxRate(base="USD", quote="CNY", date=self.friday, rate=9)],
            )
        self.assertEqual(self.snap(self.monday).daily_gain, 700)
        store_quotes(rates=[FxRate(base="USD", quote="CNY", date=self.monday, rate=8)])
        self.assertEqual(self.snap(self.monday).daily_gain, 1800)
        settle_day(self.user, self.monday, force=True)
        self.assertEqual(self.snap(self.monday).daily_gain, 1875)

    def check_extreme_percent(self, *, positive: bool, backfill: bool, boundary: bool) -> None:
        """Persist and read percent returns on a tiny base with a much larger cash movement."""
        Transaction.objects.filter(user=self.user).update(amount=1, confirmed_amount=1, shares=1)
        base = Decimal("0.01") if boundary else Decimal(1)
        amount = Decimal("999999999999.99") if boundary else Decimal(10000)
        store_quotes(
            prices=[self.price(self.friday, base, source="manual"), self.price(self.monday, base)]
        )
        settle_day(self.user, self.friday)
        fund = Asset.objects.create(code="CHANGE", type="index")
        channel = UserChannel.objects.get(user=self.user)
        if boundary:
            # Both amount and gain reach the limit of numeric(14,2). A separately
            # valued minimum-size share rounds to zero CNY at its published NAV.
            units, nav = Decimal("0.0001"), Decimal("0.0001")
        else:
            units, nav = (Decimal(1010) if positive else Decimal(990)), Decimal(10)
        order = dict(
            user=self.user, channel=channel, venue="otc", status="confirmed", trade_date=self.monday
        )
        payment = Decimal("0.01") if boundary and positive else amount
        Transaction.objects.create(
            **order,
            asset=fund,
            type="buy",
            amount=payment,
            shares=units,
            confirm_date=self.monday,
            confirmed_amount=payment,
        )
        if boundary and positive:
            Transaction.objects.create(
                **order, asset=self.asset, type="cash_dividend", amount=amount + payment, shares=0
            )
        quote = AssetPrice(asset=fund, kind="nav", date=self.monday, price=nav)
        if not backfill:
            store_quotes(prices=[quote])
        settle_day(self.user, self.monday)
        if backfill:
            self.assertIsNone(self.snap(self.monday).daily_gain)
            store_quotes(prices=[quote])
        snap = self.snap(self.monday)
        gain = amount if boundary else Decimal(100)
        gain = gain if positive else -gain
        expected = (gain * 100 / base).quantize(Decimal("0.0001"))
        self.assertEqual((snap.daily_gain, snap.daily_gain_pct), (gain, expected))
        rows = self.client.get(reverse("snapshots:list"), {"from": str(self.monday)}).json()
        self.assertEqual(rows[0]["daily_gain_pct"], str(expected))
        with patch("django.utils.timezone.localdate", return_value=self.monday):
            self.assertEqual(
                self.client.get(reverse("portfolio:summary")).json()["daily_gain_pct"],
                str(expected),
            )

    def test_extreme_gain_or_loss_over_small_base(self) -> None:
        """Exercise both signs, the amount-field boundary, and the late quote repair route."""
        for positive, backfill, boundary in product((False, True), repeat=3):
            with (
                self.subTest(positive=positive, backfill=backfill, boundary=boundary),
                transaction.atomic(),
            ):
                self.check_extreme_percent(positive=positive, backfill=backfill, boundary=boundary)
                transaction.set_rollback(True)

    def test_summary_before_evening_settlement(self) -> None:
        """Tuesday's dividend cannot appear as Wednesday's return before the scheduled job."""
        channel = UserChannel.objects.get(user=self.user)
        Transaction.objects.create(
            user=self.user,
            asset=self.asset,
            channel=channel,
            venue="otc",
            status="confirmed",
            type="cash_dividend",
            trade_date=self.tuesday,
            amount=20,
            shares=0,
        )
        for d in (self.friday, self.monday, self.tuesday):
            settle_day(self.user, d)
        self.assertEqual(self.snap(self.tuesday).daily_gain, 20)
        url = reverse("portfolio:summary")
        with patch("django.utils.timezone.localdate", return_value=self.wednesday):
            summary = self.client.get(url).json()
            self.assertEqual(summary["price_missing"], 1)
            self.assertIsNone(summary["daily_gain"])
            self.assertIsNone(summary["daily_gain_pct"])
            self.assertIn("缺价格", summary["daily_gain_reason"])
            store_quotes(prices=[self.price(self.wednesday, 11)])
            self.asset.currency = "USD"
            self.asset.save()
            summary = self.client.get(url).json()
            self.assertEqual(summary["fx_missing"], 1)
            self.assertIsNone(summary["daily_gain"])
            self.assertIn("缺汇率", summary["daily_gain_reason"])
            store_quotes(rates=[FxRate(base="USD", quote="CNY", date=self.wednesday, rate=1)])
            summary = self.client.get(url).json()
            self.assertEqual(
                (summary["daily_gain"], summary["daily_gain_pct"]), ("100.00", "10.0000")
            )
        self.assertFalse(DailySnapshot.objects.filter(user=self.user, date=self.wednesday).exists())

    def test_automatic_price_is_insert_only(self) -> None:
        """Duplicate observations preserve the first automatic NAV and all manual overrides."""
        store_quotes(prices=[self.price(self.monday, 11)])
        settle_day(self.user, self.monday)
        store_quotes(prices=[self.price(self.monday, 12)])
        settle_day(self.user, self.tuesday)
        self.assertEqual(
            (self.snap(self.tuesday).total_market_value, self.snap(self.tuesday).daily_gain),
            (1100, 0),
        )
        store_quotes(
            prices=[self.price(self.monday, 13, source="manual"), self.price(self.monday, 14)]
        )
        record = AssetPrice.objects.get(asset=self.asset, date=self.monday, kind="nav")
        self.assertEqual((record.price, record.source), (13, "manual"))
