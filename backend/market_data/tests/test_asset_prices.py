"""HTTP contract for the asset chart, including historic catalog links."""

from datetime import date, timedelta
from decimal import Decimal

from django.contrib.auth.models import User
from django.test import TestCase
from django.urls import reverse

from core.tests.clients import open_page
from market_data.models import Asset, AssetPrice


class AssetPriceRangeTests(TestCase):
    """The series is shared, strictly dated, and independent of holdings or pagination."""

    bounds = {"from": "2026-01-01", "to": "2026-01-31"}

    def setUp(self) -> None:
        """Mix different sources, kinds, codes and a gap between observations."""
        open_page(self.client, User.objects.create_user("chart", email="chart@example.test"))
        self.asset = Asset.objects.create(code="ETF", type="index", is_listed=True)
        self.url = reverse("market_data:asset-prices", args=[self.asset.code])
        other = Asset.objects.create(code="OTHER", type="index")
        for asset, kind, day, price, source in [
            (self.asset, "nav", 31, "99999999.9999", "manual"),
            (self.asset, "nav", 1, "0.0000", "auto"),
            (self.asset, "close", 1, "1.2345", "auto"),
            (self.asset, "iopv", 2, "3.4567", "manual"),
            (other, "nav", 1, "0.0001", "auto"),
        ]:
            AssetPrice.objects.create(
                asset=asset, date=date(2026, 1, day), kind=kind, price=price, source=source
            )

    def test_original_prices_ascending_and_inclusive(self) -> None:
        """No synthetic points, IOPV substitutions, currency conversions or other assets."""
        nav = [
            {"date": "2026-01-01", "price": "0.0000", "source": "auto"},
            {"date": "2026-01-31", "price": "99999999.9999", "source": "manual"},
        ]
        self.assertEqual(self.client.get(self.url, self.bounds).json(), nav)
        self.assertEqual(
            self.client.get(
                self.url, {"from": "0001-01-01", "to": "9999-12-31", "kind": "nav"}
            ).json(),
            nav,
        )
        self.assertEqual(
            self.client.get(self.url, self.bounds | {"kind": "close"}).json(),
            [{"date": "2026-01-01", "price": "1.2345", "source": "auto"}],
        )
        self.assertEqual(
            self.client.get(self.url, {"from": "2026-01-02", "to": "2026-01-30"}).json(), []
        )
        self.assertEqual(
            self.client.get(self.url, self.bounds | {"from": "2026-01-31"}).json(), nav[1:]
        )

    def test_shared_series_is_not_paginated(self) -> None:
        """All actual quotes are returned even if a caller sends page parameters."""
        days = [date(2024, 1, 1) + timedelta(days=n) for n in range(400)]
        AssetPrice.objects.bulk_create(
            [
                AssetPrice(asset=self.asset, date=d, kind="nav", price=Decimal("1.0001"))
                for d in reversed(days)
            ]
        )
        open_page(self.client, User.objects.create_user("second", email="second@example.test"))
        params = {"from": str(days[0]), "to": str(days[-1]), "page_size": "1", "page": "2"}
        rows = self.client.get(self.url, params).json()
        self.assertEqual([p["date"] for p in rows], [str(d) for d in days])

    def test_bad_query(self) -> None:
        """Reject missing, reversed and noncanonical dates and unsupported series."""
        for params in [
            {},
            {"from": "2026-01-01"},
            {"to": "2026-01-01"},
            self.bounds | {"from": "2026-02-01"},
            self.bounds | {"from": "2026-1-1"},
            self.bounds | {"from": "20260101"},
            self.bounds | {"to": "2026-02-29"},
            self.bounds | {"to": ""},
            self.bounds | {"kind": "iopv"},
            self.bounds | {"kind": ""},
        ]:
            with self.subTest(params=params):
                self.assertEqual(self.client.get(self.url, params).status_code, 400)

    def test_exact_codes_and_authentication(self) -> None:
        """Read reserved characters exactly through the query endpoint only."""
        query = reverse("market_data:asset-prices-by-code")
        for index, code in enumerate(("A", "A/prices", "sync", "A/B", "..", "A\nB", "中+文"), 1):
            asset = Asset.objects.create(code=code, type="index")
            AssetPrice.objects.create(asset=asset, kind="nav", date=date(2026, 1, 1), price=index)
            rows = self.client.get(query, self.bounds | {"code": code}).json()
            self.assertEqual(rows[0]["price"], f"{index}.0000")
            if code in {"A", "sync"}:
                path = reverse("market_data:asset-prices", args=[code])
                self.assertEqual(self.client.get(path, self.bounds).json(), rows)
        self.assertEqual(self.client.get("/api/portfolio/assets/A%2Fprices/").status_code, 404)
        self.assertEqual(
            self.client.get("/api/market-data/assets/A%2FB/prices/", self.bounds).status_code,
            404,
        )
        self.assertEqual(self.client.get(query, self.bounds).status_code, 404)
        self.assertEqual(self.client.get(query, self.bounds | {"code": "A\x00"}).status_code, 404)
        self.assertEqual(
            self.client.get("/api/market-data/assets/A%00/prices/", self.bounds).status_code, 404
        )
        self.assertEqual(self.client.get("/api/portfolio/assets/A%00/").status_code, 404)
        self.assertEqual(self.client.get("/api/portfolio/asset-detail/?code=A%00").status_code, 404)
        self.assertEqual(
            self.client.get(
                reverse("market_data:asset-prices", args=["NONE"]), self.bounds
            ).status_code,
            404,
        )
        self.client.logout()
        self.assertEqual(self.client.get(self.url, self.bounds).status_code, 403)
        self.assertEqual(self.client.get(query, self.bounds | {"code": "ETF"}).status_code, 403)
