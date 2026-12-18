"""共享汇率列表、筛选、验证和访问控制。"""

from datetime import UTC, date, datetime, timedelta
from unittest.mock import patch
from urllib.parse import urlencode

from django.contrib.auth.models import User
from django.test import TestCase
from django.urls import reverse

from core.tests.clients import open_page
from market_data.models import FxRate


class FxRateApiTests(TestCase):
    """维护共享货币对的手工汇率。"""

    day = date(2026, 11, 20)
    key = {"base": "USD", "quote": "CNY", "date": str(day)}

    def setUp(self) -> None:
        """使用已登录的汇率维护用户。"""
        open_page(self.client, User.objects.create_user("editor", email="editor@example.test"))
        self.url = reverse("market_data:fx-rate-list")
        self.target = f"{self.url}?{urlencode(self.key)}"

    def test_shared_pagination_and_pair_selection(self) -> None:
        """同日多币种排序确定，整页数和上限与账本列表一致。"""
        self.assertEqual(self.url, "/api/market-data/fx-rates/")
        FxRate.objects.bulk_create(
            FxRate(base="USD", quote="CNY", date=self.day - timedelta(days=i), rate=7)
            for i in range(101)
        )
        euro = self.key | {"base": "EUR", "rate": "8.123456"}
        self.assertEqual(
            self.client.post(self.url, euro, content_type="application/json").status_code, 200
        )
        open_page(self.client, User.objects.create_user("peer", email="peer@example.test"))
        listing = self.client.get(self.url).json()
        self.assertEqual((listing["count"], len(listing["results"])), (102, 20))
        self.assertEqual(listing["results"][0], euro | {"source": "manual"})
        self.assertEqual(listing["results"][1], self.key | {"source": "auto", "rate": "7.000000"})
        pair = {"base": "USD", "quote": "CNY", "page_size": "101"}
        first = self.client.get(self.url, pair).json()
        self.assertEqual((first["count"], len(first["results"])), (101, 100))
        second = self.client.get(self.url, pair | {"page": "2"}).json()
        self.assertEqual(len(second["results"]), 1)
        self.assertEqual(second["results"][0]["date"], str(self.day - timedelta(days=100)))
        self.assertEqual(self.client.delete(f"{self.url}?{urlencode(euro)}").status_code, 204)
        self.assertEqual(FxRate.objects.count(), 101)

    def test_invalid_keys_dates_rates_and_access(self) -> None:
        """拒绝倒置或残缺的币种对、非法日期、精度错误和未登录请求。"""
        for pair in (
            {"base": "USD"},
            {"quote": "CNY"},
            {"base": "CNY", "quote": "USD"},
            {"base": "CNY", "quote": "CNY"},
            {"base": "usd", "quote": "CNY"},
            {"base": "US1", "quote": "CNY"},
            {"base": "USD", "quote": ""},
        ):
            self.assertEqual(self.client.get(self.url, pair).status_code, 400)
            self.assert_invalid_key(pair | {"date": str(self.day)})
        self.assert_invalid_key({"base": "USD", "quote": "CNY"})
        for day in ("20261120", "2026-02-29", "2026-1-1", ""):
            self.assert_invalid_key(self.key | {"date": day})
        for rate in ("", "0", "-1", "7.1234567", "1000000000000", "NaN", "Infinity", None, True):
            response = self.client.post(
                self.url, self.key | {"rate": rate}, content_type="application/json"
            )
            self.assertEqual(response.status_code, 400)
        self.client.logout()
        self.assertEqual(self.client.get(self.url).status_code, 403)
        self.assertEqual(self.client.post(self.url, self.key | {"rate": "7"}).status_code, 403)
        self.assertEqual(self.client.delete(self.target).status_code, 403)
        self.assertFalse(FxRate.objects.exists())

    def assert_invalid_key(self, key: dict[str, str]) -> None:
        """校验写入和删除使用相同键。"""
        response = self.client.post(self.url, key | {"rate": "7"}, content_type="application/json")
        self.assertEqual(response.status_code, 400)
        self.assertEqual(self.client.delete(f"{self.url}?{urlencode(key)}").status_code, 400)

    def test_shanghai_midnight(self) -> None:
        """仅允许写入上海当日或以前的汇率。"""
        now = datetime(2026, 11, 19, 16, 0, tzinfo=UTC)
        with patch("market_data.serializers.fx_rates.timezone.now", return_value=now):
            for day, status in (("2026-11-21", 400), ("2026-11-20", 200)):
                body = self.key | {"date": day, "rate": "7"}
                response = self.client.post(self.url, body, content_type="application/json")
                self.assertEqual(response.status_code, status)
