"""行情同步结果和个人偏好由独立接口维护。"""

from datetime import date, datetime
from decimal import Decimal
from unittest.mock import patch

from django.contrib.auth.models import User
from django.test import TestCase
from django.urls import reverse

from channels.models import UserChannel
from core.tests.clients import open_page
from market_data.models import Asset
from market_data.providers import sources
from preferences.models import UserPreferences
from quote_sync.models import QuoteSyncState
from transactions.models import Transaction


class SyncStatusTests(TestCase):
    """读状态不创建账本记录，也不能修改任务回执。"""

    defaults: dict[str, object] = {
        "has_price_targets": False,
        "price_synced_at": None,
        "fx_synced_at": None,
        "last_sync_failures": [],
    }

    def setUp(self) -> None:
        """从一个尚未同步过的账号开始。"""
        self.user = User.objects.create_user("reader", email="reader@example.test")
        open_page(self.client, self.user)
        self.prefs = reverse("preferences:preferences")
        self.url = reverse("quote_sync:status")
        self.sync_url = reverse("quote_sync:sync")

    def test_status_is_readonly_and_scoped(self) -> None:
        """不暴露其他账号的记录，读取与修改偏好均不会创建任务状态。"""
        self.assertEqual(self.url, "/api/quote-sync/status/")
        self.assertEqual(self.sync_url, "/api/quote-sync/")
        self.assertEqual(self.client.get(self.sync_url).status_code, 405)
        self.assertEqual(self.client.post(self.url).status_code, 405)
        self.assertEqual(self.client.get("/api/portfolio/sync-status/").status_code, 404)
        other = User.objects.create_user("other", email="other@example.test")
        QuoteSyncState.objects.create(
            user=other, last_sync_failures=[{"code": "private", "reason": "暂缺"}]
        )
        response = self.client.get(f"{self.url}?user={other.pk}")
        self.assertEqual(response.json(), self.defaults)
        self.assertIn("no-store", response.headers["Cache-Control"])
        self.assertEqual(
            self.client.patch(self.url, {}, content_type="application/json").status_code, 405
        )
        self.assertEqual(self.client.get(self.url, HTTP_X_USER_ID=str(other.pk)).status_code, 403)
        self.assertEqual(
            self.client.post(self.sync_url, HTTP_X_USER_ID=str(other.pk)).status_code,
            403,
        )
        self.assertFalse(UserPreferences.objects.exists())
        self.client.patch(self.prefs, {"theme": "dark"}, content_type="application/json")
        self.assertFalse(QuoteSyncState.objects.filter(user=self.user).exists())
        self.client.logout()
        self.assertEqual(self.client.get(self.url).status_code, 403)
        self.assertEqual(self.client.post(self.sync_url).status_code, 403)

    def test_sync_respects_changes_and_exposes_source_status(self) -> None:
        """已关闭的源不发请求，重新开启后任务的时间和失败项可读且受保护。"""
        day = date(2026, 12, 11)
        now = datetime(2026, 12, 12, 11, tzinfo=sources.SHANGHAI)
        clock = patch("django.utils.timezone.now", return_value=now)
        clock.start()
        self.addCleanup(clock.stop)
        self.defaults = self.defaults | {"has_price_targets": True}
        Transaction.objects.create(
            user=self.user,
            asset=Asset.objects.create(code="510300", type="index"),
            channel=UserChannel.objects.create(user=self.user, name="测试"),
            type="buy",
            status="confirmed",
            venue="otc",
            trade_date=day,
            confirm_date=day,
            confirmed_amount=10,
            amount=10,
            shares=1,
        )
        self.client.patch(
            self.prefs, {"price_sync_enabled": False}, content_type="application/json"
        )
        with (
            patch.object(sources, "fund_prices") as prices,
            patch.object(sources, "usd_cny_rates", side_effect=sources.QuoteSourceError("断流")),
        ):
            result = self.client.post(self.sync_url).json()
        prices.assert_not_called()
        self.assertEqual(result["fx"], {"success": 0, "failed": 1})
        failures = [{"code": "USD/CNY", "kind": "fx", "date": day.isoformat(), "reason": "断流"}]
        failed = self.defaults | {"last_sync_failures": failures}
        self.assertEqual(self.client.get(self.url).json(), failed)
        updated = self.client.patch(
            self.prefs, {"price_sync_enabled": True}, content_type="application/json"
        )
        self.assertTrue(updated.json()["price_sync_enabled"])
        self.assertEqual(self.client.get(self.url).json(), failed)
        with (
            patch.object(
                sources,
                "fund_prices",
                side_effect=lambda a, k, days: dict.fromkeys(days, Decimal(2)),
            ),
            patch.object(sources, "usd_cny_rates", return_value={day: Decimal("6.680591")}),
        ):
            result = self.client.post(self.sync_url).json()
        self.assertEqual(result["price"], {"success": 1, "failed": 0, "failures": []})
        self.assertEqual(result["fx"], {"success": 1, "failed": 0})
        done = self.defaults | {"price_synced_at": now.isoformat(), "fx_synced_at": now.isoformat()}
        self.assertEqual(self.client.get(self.url).json(), done)
        self.client.patch(self.prefs, {"fx_sync_enabled": False}, content_type="application/json")
        self.assertEqual(self.client.get(self.url).json(), done)

    def test_preference_update_during_sync(self) -> None:
        """同步请求在途时修改偏好，任务结束不能覆盖用户的修改。"""

        def change_preferences(*args: object, **kwargs: object) -> dict[date, Decimal]:
            response = self.client.patch(
                self.prefs,
                {"theme": "dark", "fx_sync_enabled": False},
                content_type="application/json",
            )
            self.assertEqual(response.status_code, 200)
            raise sources.QuoteSourceError("断流")

        with patch.object(sources, "usd_cny_rates", side_effect=change_preferences):
            self.assertEqual(self.client.post(self.sync_url).status_code, 200)
        prefs = self.client.get(self.prefs).json()
        self.assertEqual(prefs["theme"], "dark")
        self.assertFalse(prefs["fx_sync_enabled"])
        self.assertEqual(
            self.client.get(self.url).json()["last_sync_failures"][0]["reason"], "断流"
        )
