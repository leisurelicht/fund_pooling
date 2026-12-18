"""Manual shared quote maintenance, settlement repairs, and source precedence."""

from datetime import date, timedelta
from unittest.mock import patch

from django.contrib.auth.models import User
from django.db import DataError
from django.test import TestCase
from django.urls import reverse

from channels.models import UserChannel
from core.tests.clients import open_page
from market_data.models import Asset, AssetPrice, AssetRule, FxRate
from market_data.services.quotes import store_quotes
from snapshots.models import DailySnapshot
from snapshots.returns import REASON_OPENING
from snapshots.settlement import settle_day
from transactions.models import Transaction


class ManualPriceSettlementTests(TestCase):
    """Verify provisional repairs using frozen quantities before queued replays run."""

    friday = date(2026, 11, 20)
    monday = date(2026, 11, 23)
    tuesday = date(2026, 11, 24)
    wednesday = date(2026, 11, 25)

    def setUp(self) -> None:
        """The editor owns no units in either of the two affected accounts."""
        open_page(self.client, User.objects.create_user("editor", email="editor@example.test"))
        self.asset = Asset.objects.create(code="ETF", type="index", is_listed=True)
        self.url = reverse("market_data:asset-prices", args=[self.asset.code])
        self.user = self.holder("owner", 100)

    def holder(self, name: str, units: int) -> User:
        """Start with an OTC purchase at ten per unit."""
        user = User.objects.create_user(name, email=f"{name}@example.test")
        channel = UserChannel.objects.create(user=user, name="测试", type="bank")
        Transaction.objects.create(
            user=user,
            channel=channel,
            asset=self.asset,
            venue="otc",
            type="buy",
            status="confirmed",
            trade_date=self.friday,
            confirm_date=self.friday,
            confirmed_amount=units * 10,
            amount=units * 10,
            shares=units,
        )
        return user

    def put_price(self, day: date, price: int, kind: str = "nav") -> None:
        """Write through the public endpoint."""
        response = self.client.post(
            self.url,
            {"date": str(day), "kind": kind, "price": price},
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 200)

    def delete_price(self, day: date, kind: str = "nav") -> None:
        """Delete the one observation."""
        self.assertEqual(self.client.delete(f"{self.url}?date={day}&kind={kind}").status_code, 204)

    def snap(self, day: date) -> DailySnapshot:
        """Reload after the API transaction."""
        return DailySnapshot.objects.get(user=self.user, date=day)

    def test_shared_old_mark_edit_delete_and_repair(self) -> None:
        """Two zero-gap estimates borrow Friday. Only Wednesday's return can change afterward."""
        other = self.holder("peer", 10)
        self.put_price(self.friday, 10)
        self.put_price(self.wednesday, 13)
        for user in (self.user, other):
            for day in (self.friday, self.monday, self.tuesday, self.wednesday):
                settle_day(user, day)
        # A later ledger edit must not participate in any of these repairs.
        Transaction.objects.filter(user=self.user).update(
            shares=500, amount=5000, confirmed_amount=5000
        )
        self.put_price(self.monday, 77, "close")
        self.put_price(self.friday, 55, "iopv")
        self.assertEqual(self.snap(self.monday).total_market_value, 1000)
        self.put_price(self.friday, 11)
        self.assertEqual(self.snap(self.friday).total_market_value, 1000)
        for day in (self.monday, self.tuesday):
            snap = self.snap(day)
            self.assertEqual((snap.missing_price, snap.missing_fx), (0, 0))
            self.assertEqual((snap.total_market_value, snap.remaining_cost), (1100, 1000))
            self.assertEqual(
                DailySnapshot.objects.get(user=other, date=day).total_market_value, 110
            )
        self.assertEqual(self.snap(self.wednesday).daily_gain, 200)
        self.delete_price(self.friday)
        for day in (self.monday, self.tuesday):
            snap = self.snap(day)
            self.assertEqual((snap.total_market_value, snap.missing_price), (0, 1))
            self.assertTrue(snap.price_dependencies.filter(date=self.friday).exists())
        self.assertIsNone(self.snap(self.wednesday).daily_gain)
        self.put_price(self.monday, 11)
        self.put_price(self.tuesday, 12)
        for day in (self.monday, self.tuesday, self.wednesday):
            self.assertEqual(self.snap(day).daily_gain, 100)
            self.assertFalse(self.snap(day).price_dependencies.exists())
        self.delete_price(self.monday)
        self.put_price(self.tuesday, 42)
        self.assertEqual(self.snap(self.monday).total_market_value, 1100)
        self.assertEqual(self.snap(self.tuesday).total_market_value, 1200)
        self.assertEqual(self.snap(self.wednesday).daily_gain, 100)

    def test_deletion_falls_back_and_restores_missing_release_dates(self) -> None:
        """At the third missed close, no stale price or cost may leak into totals."""
        Transaction.objects.filter(user=self.user).update(
            venue="exchange", confirm_date=None, confirmed_amount=None
        )
        self.put_price(self.friday, 10, "close")
        self.put_price(self.monday, 11, "close")
        for day in (self.friday, self.tuesday, self.wednesday):
            settle_day(self.user, day)
        self.delete_price(self.monday, "close")
        self.assertEqual(self.snap(self.tuesday).total_market_value, 1000)
        self.assertEqual(self.snap(self.tuesday).daily_gain, 0)
        snap = self.snap(self.wednesday)
        self.assertEqual(
            (snap.missing_price, snap.total_market_value, snap.remaining_cost), (1, 0, 0)
        )
        self.assertEqual(
            set(snap.price_dependencies.filter(scope="valuation").values_list("date", flat=True)),
            {self.monday, self.tuesday, self.wednesday},
        )
        store_quotes(
            prices=[AssetPrice(asset=self.asset, date=self.monday, kind="close", price=12)]
        )
        self.assertEqual(self.snap(self.tuesday).total_market_value, 1200)
        self.assertEqual(self.snap(self.wednesday).daily_gain, 0)

    def test_intervening_opening_uses_entry_date_and_frozen_shares(self) -> None:
        """An intervening opening has a separate price dependency from the later close."""
        Transaction.objects.filter(user=self.user).update(
            type="opening_balance", trade_date=self.monday, confirm_date=None, confirmed_amount=None
        )
        self.put_price(self.friday, 10)
        self.put_price(self.tuesday, 12)
        settle_day(self.user, self.friday)
        settle_day(self.user, self.tuesday)
        self.assertEqual(self.snap(self.tuesday).daily_gain, 200)
        Transaction.objects.filter(user=self.user).update(shares=999)
        self.put_price(self.friday, 11)
        self.assertEqual(self.snap(self.tuesday).daily_gain, 100)
        self.delete_price(self.friday)
        self.assertEqual(self.snap(self.tuesday).daily_gain_reason, REASON_OPENING)
        self.put_price(self.monday, 9)
        snap = self.snap(self.tuesday)
        self.assertEqual((snap.total_market_value, snap.daily_gain), (1200, 300))
        self.assertFalse(snap.price_dependencies.exists())

    def test_fx_only_dependency_keeps_price_revisable(self) -> None:
        """Before a foreign rate arrives an exact, same-day price may still disappear."""
        self.asset.currency = "USD"
        self.asset.save()
        Transaction.objects.filter(user=self.user).update(fx_rate=7)
        self.put_price(self.friday, 10)
        settle_day(self.user, self.friday)
        snap = self.snap(self.friday)
        self.assertEqual((snap.missing_price, snap.missing_fx), (0, 1))
        self.assertFalse(snap.price_dependencies.exists())
        self.delete_price(self.friday)
        self.assertEqual(self.snap(self.friday).missing_price, 1)
        self.put_price(self.friday, 11)
        self.put_price(self.friday, 12)
        store_quotes(rates=[FxRate(base="USD", quote="CNY", date=self.friday, rate=7)])
        self.assertEqual(self.snap(self.friday).total_market_value, 8400)

    def test_lagged_nav_and_atomic_rollback(self) -> None:
        """Keep the disclosure lag on fallback. An interrupted repair rolls back the quote."""
        AssetRule.objects.create(
            asset=self.asset, effective_from=self.friday, announcement="T+1", nav_lag_days=1
        )
        self.put_price(self.friday, 10)
        self.put_price(self.monday, 11)
        settle_day(self.user, self.wednesday)
        with patch("snapshots.repairs.refresh_return", side_effect=DataError):
            response = self.client.delete(f"{self.url}?date={self.monday}&kind=nav")
            self.assertEqual(response.status_code, 400)
        self.assertTrue(self.asset.prices.filter(date=self.monday).exists())
        self.assertEqual(self.snap(self.wednesday).total_market_value, 1100)
        self.delete_price(self.monday)
        self.assertEqual(self.snap(self.wednesday).total_market_value, 1000)
        self.put_price(self.friday + timedelta(days=1), 12)
        self.assertEqual(self.snap(self.wednesday).total_market_value, 1200)
