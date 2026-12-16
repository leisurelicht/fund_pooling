"""Manual shared quote maintenance, settlement repairs, and source precedence."""

from datetime import date, datetime, timedelta
from decimal import Decimal
from unittest.mock import patch
from urllib.parse import urlencode
from zoneinfo import ZoneInfo

from django.contrib.auth.models import User
from django.db import DataError
from django.test import TestCase
from django.urls import reverse

from channels.models import UserChannel
from portfolio.domain.snapshots import REASON_OPENING, settle_day, store_quotes
from portfolio.models import Asset, AssetPrice, AssetRule, DailySnapshot, FxRate, Transaction


class ManualPriceApiTests(TestCase):
    """Read all price kinds and change only the specified date, asset and kind."""

    key = {"date": "2026-01-05", "kind": "nav"}

    def setUp(self) -> None:
        """Use a code that also has its own sync route."""
        self.user = User.objects.create_user("editor", email="editor@example.test")
        self.client.force_login(self.user)
        self.asset = Asset.objects.create(code="sync", type="index", is_listed=True)
        self.url = reverse("portfolio:asset-prices", args=[self.asset.code])
        self.history = reverse("portfolio:asset-price-list")
        self.post_data = self.key | {"price": "1.2500"}

    def test_upsert_auto_then_delete_and_sync(self) -> None:
        """Promote the same row, block auto overwrite and allow sync again once removed."""
        price = AssetPrice.objects.create(
            asset=self.asset, price=10, provider="provider", **self.key
        )
        url = f"{self.url}?{urlencode(self.key)}"
        response = self.client.delete(url)
        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.json(), {"detail": "自动同步的价格不可删除"})
        for value in ("10.0000", "0.0001", "99999999.9999"):
            data = self.key | {"price": value}
            response = self.client.post(
                self.url,
                data | {"source": "auto", "provider": "fake"},
                content_type="application/json",
            )
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.json(), data | {"source": "manual"})
            price.refresh_from_db()
            self.assertEqual(
                (price.price, price.source, price.provider), (Decimal(value), "manual", "")
            )
        automatic = AssetPrice(asset=self.asset, date=price.date, kind="nav", price=12)
        self.assertEqual(store_quotes(prices=[automatic]), 0)
        self.assertEqual(self.client.delete(url).status_code, 204)
        self.assertFalse(self.asset.prices.exists())
        self.assertEqual(self.client.delete(url).status_code, 404)
        self.assertEqual(store_quotes(prices=[automatic]), 1)
        self.assertEqual(self.asset.prices.get().source, "auto")

    def test_query_routes_history_and_shared_quotes(self) -> None:
        """An authenticated non-holder sees old IOPV without changing the chart contract."""
        query = reverse("portfolio:asset-prices-by-code")
        for code in ("..", "A/prices", "A/B", "A\nB", "中+文"):
            asset = Asset.objects.create(code=code, type="index", is_listed=True)
            url = f"{query}?{urlencode({'code': code})}"
            for kind in ("iopv", "nav", "close"):
                body = self.post_data | {"kind": kind}
                self.assertEqual(
                    self.client.post(url, body, content_type="application/json").json(),
                    body | {"source": "manual"},
                )
            self.assertEqual(asset.prices.count(), 3)
        self.client.force_login(User.objects.create_user("reader", email="reader@example.test"))
        params = {"code": "..", "from": self.key["date"], "to": self.key["date"]}
        self.assertEqual(
            self.client.get(self.history, params).json(),
            [
                self.post_data | {"kind": kind, "source": "manual"}
                for kind in ("close", "iopv", "nav")
            ],
        )
        self.assertEqual(self.client.get(query, params | {"kind": "iopv"}).status_code, 400)
        key = self.key | {"kind": "iopv", "code": ".."}
        self.assertEqual(self.client.delete(f"{query}?{urlencode(key)}").status_code, 204)
        self.assertEqual(AssetPrice.objects.filter(kind="iopv").count(), 4)
        self.assertFalse(self.asset.prices.exists())

    def test_invalid_keys_dates_prices_and_authentication(self) -> None:
        """Reject malformed keys, future dates, nonpositive or imprecise values without writes."""
        for key in (
            {},
            {"date": "2026-01-01"},
            {"kind": "close"},
            self.key | {"kind": ""},
            self.key | {"kind": "wrong"},
            self.key | {"date": "20260101"},
            self.key | {"date": "2026-02-29"},
        ):
            with self.subTest(key=key):
                response = self.client.post(
                    self.url, key | {"price": "1"}, content_type="application/json"
                )
                self.assertEqual(response.status_code, 400)
                self.assertEqual(
                    self.client.delete(f"{self.url}?{urlencode(key)}").status_code, 400
                )
        for price in ("", "0", "-1", "0.00001", "100000000", "NaN", "Infinity", None, True):
            with self.subTest(price=price):
                response = self.client.post(
                    self.url, self.key | {"price": price}, content_type="application/json"
                )
                self.assertEqual(response.status_code, 400)
        self.assertEqual(self.client.get(self.history, {"code": self.asset.code}).status_code, 400)
        self.assertEqual(
            self.client.post(
                reverse("portfolio:asset-prices", args=["NONE"]),
                self.post_data,
                content_type="application/json",
            ).status_code,
            404,
        )
        self.client.logout()
        self.assertEqual(self.client.get(self.history).status_code, 403)
        self.assertEqual(self.client.post(self.url, self.post_data).status_code, 403)
        self.assertEqual(self.client.delete(f"{self.url}?{urlencode(self.key)}").status_code, 403)
        self.assertFalse(AssetPrice.objects.exists())

    def test_shanghai_date_boundary(self) -> None:
        """A date becomes eligible at midnight Shanghai, irrespective of server timezone."""
        now = datetime(2026, 1, 4, 16, 0, tzinfo=ZoneInfo("UTC"))
        with patch("portfolio.serializers.assets.timezone.now", return_value=now):
            for day, expected in (("2026-01-06", 400), ("2026-01-05", 200)):
                data = self.post_data | {"date": day}
                response = self.client.post(self.url, data, content_type="application/json")
                self.assertEqual(response.status_code, expected)


class ManualPriceSettlementTests(TestCase):
    """Revise only still-dependent holdings, using frozen settlement quantities."""

    friday = date(2026, 11, 20)
    monday = date(2026, 11, 23)
    tuesday = date(2026, 11, 24)
    wednesday = date(2026, 11, 25)

    def setUp(self) -> None:
        """The editor owns no units in either of the two affected accounts."""
        self.client.force_login(User.objects.create_user("editor", email="editor@example.test"))
        self.asset = Asset.objects.create(code="ETF", type="index", is_listed=True)
        self.url = reverse("portfolio:asset-prices", args=[self.asset.code])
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
        Transaction.objects.filter(user=self.user).update(shares=500, amount=5000)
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
        Transaction.objects.filter(user=self.user).update(venue="exchange")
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
            type="opening_balance", trade_date=self.monday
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
        with patch("portfolio.domain.snapshots._refresh_return", side_effect=DataError):
            response = self.client.delete(f"{self.url}?date={self.monday}&kind=nav")
            self.assertEqual(response.status_code, 400)
        self.assertTrue(self.asset.prices.filter(date=self.monday).exists())
        self.assertEqual(self.snap(self.wednesday).total_market_value, 1100)
        self.delete_price(self.monday)
        self.assertEqual(self.snap(self.wednesday).total_market_value, 1000)
        self.put_price(self.friday + timedelta(days=1), 12)
        self.assertEqual(self.snap(self.wednesday).total_market_value, 1200)
