"""Manual price API and automatic source precedence."""

from datetime import datetime
from decimal import Decimal
from unittest.mock import patch
from urllib.parse import urlencode
from zoneinfo import ZoneInfo

from django.contrib.auth.models import User
from django.test import TestCase
from django.urls import reverse

from core.tests.clients import open_page
from market_data.models import Asset, AssetPrice
from market_data.services.quotes import store_quotes


class ManualPriceApiTests(TestCase):
    """Read all price kinds and change only the specified date, asset and kind."""

    key = {"date": "2026-01-05", "kind": "nav"}

    def setUp(self) -> None:
        """Use a code that also has its own sync route."""
        self.user = User.objects.create_user("editor", email="editor@example.test")
        open_page(self.client, self.user)
        self.asset = Asset.objects.create(code="sync", type="index", is_listed=True)
        self.url = reverse("market_data:asset-prices", args=[self.asset.code])
        self.history = reverse("market_data:asset-price-list")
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
        query = reverse("market_data:asset-prices-by-code")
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
        open_page(self.client, User.objects.create_user("reader", email="reader@example.test"))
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
                reverse("market_data:asset-prices", args=["NONE"]),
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
        with patch("market_data.serializers.assets.timezone.now", return_value=now):
            for day, expected in (("2026-01-06", 400), ("2026-01-05", 200)):
                data = self.post_data | {"date": day}
                response = self.client.post(self.url, data, content_type="application/json")
                self.assertEqual(response.status_code, expected)
