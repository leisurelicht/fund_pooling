"""汇率自动同步与手工报价的优先级。"""

from datetime import date, datetime
from decimal import Decimal
from unittest.mock import patch
from urllib.parse import urlencode

from django.contrib.auth.models import User
from django.test import TestCase
from django.urls import reverse

from core.tests.clients import open_page
from market_data.models import FxRate
from market_data.providers import sources
from market_data.services.quotes import store_quotes


class FxRateTests(TestCase):
    """汇率写入只改变共享行情，不修改账本的同步时间或成交汇率。"""

    day = date(2026, 11, 20)
    key = {"base": "USD", "quote": "CNY", "date": str(day)}

    def setUp(self) -> None:
        """从无设置的空账本开始。"""
        open_page(self.client, User.objects.create_user("editor", email="editor@example.test"))
        self.url = reverse("market_data:fx-rate-list")
        self.target = f"{self.url}?{urlencode(self.key)}"

    def test_manual_priority_until_deleted(self) -> None:
        """手工填写、同日覆盖与删除都不推进成功时间，删除后才恢复自动同步。"""
        settings = reverse("quote_sync:status")
        sync = reverse("quote_sync:sync")
        initial = self.client.get(settings).json()
        self.assertIsNone(initial["fx_synced_at"])
        response = self.client.post(
            self.url, self.key | {"rate": "7.2500"}, content_type="application/json"
        )
        self.assertEqual(response.status_code, 200)
        expected = self.key | {"rate": "7.250000", "source": "manual"}
        self.assertEqual(response.json(), expected)
        self.assertEqual(self.client.get(settings).json(), initial)
        now = datetime(2026, 11, 21, 10, tzinfo=sources.SHANGHAI)
        with (
            patch("quote_sync.services.timezone.now", return_value=now),
            patch.object(sources, "usd_cny_rates", return_value={self.day: Decimal("6.75")}) as fx,
        ):
            self.assertEqual(self.client.post(sync).json()["fx"], {"success": 0, "failed": 0})
            fx.assert_not_called()
            self.assertEqual(self.client.get(self.url).json()["results"], [expected])
            self.assertEqual(self.client.delete(self.target).status_code, 204)
            self.assertEqual(self.client.delete(self.target).status_code, 404)
            self.assertEqual(self.client.get(settings).json(), initial)
            self.assertEqual(self.client.post(sync).json()["fx"], {"success": 1, "failed": 0})
            fx.assert_called_once_with({self.day})
        saved = self.client.get(settings).json()
        self.assertEqual(saved["fx_synced_at"], now.isoformat())
        row = FxRate.objects.get()
        self.assertEqual((row.source, row.provider), ("auto", sources.FX_PROVIDER))
        self.assertEqual(self.client.delete(self.target).status_code, 409)
        for value in ("6.750000", "0.000001", "999999999999.999999"):
            body = self.key | {"rate": value, "source": "auto", "provider": "fake"}
            self.assertEqual(
                self.client.post(self.url, body, content_type="application/json").json(),
                expected | {"rate": value},
            )
            row.refresh_from_db()
            self.assertEqual((row.rate, row.source, row.provider), (Decimal(value), "manual", ""))
            # 已在途中、迟于手工请求落库的自动行情也不能覆盖。
            auto = FxRate(base="USD", quote="CNY", date=self.day, rate=8)
            self.assertEqual(store_quotes(rates=[auto]), 0)
            self.assertEqual(FxRate.objects.get().rate, Decimal(value))
        self.assertEqual(self.client.get(settings).json(), saved)
