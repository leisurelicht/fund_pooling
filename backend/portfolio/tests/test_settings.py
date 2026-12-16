"""用户设置接口和手动同步的联动。"""

from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime
from decimal import Decimal
from threading import Event
from typing import Any
from unittest.mock import patch

from django.contrib.auth.models import User
from django.db import connection, connections, transaction
from django.test import TestCase, TransactionTestCase
from django.urls import reverse
from rest_framework.test import APIClient

from channels.models import UserChannel
from market_data.models import Asset
from market_data.providers import sources
from portfolio.models import Transaction, UserSettings


class SettingsTests(TestCase):
    """每个用户只能修改自己的开关，不能篡改同步任务的回执。"""

    defaults: dict[str, object] = {
        "price_sync_enabled": True,
        "fx_sync_enabled": True,
        "price_synced_at": None,
        "fx_synced_at": None,
        "last_sync_failures": [],
    }

    def setUp(self) -> None:
        """每次从一个尚未访问过设置页的用户开始。"""
        self.user = User.objects.create_user("reader", email="reader@example.test")
        self.client.force_login(self.user)
        self.url = reverse("portfolio:settings")

    def test_first_read_creates_one_row(self) -> None:
        """空清单、尚未同步的时间和默认开关符合约定。"""
        self.assertEqual(self.url, "/api/portfolio/settings/")
        self.assertEqual(self.client.get(self.url).json(), self.defaults)
        stored = UserSettings.objects.get(user=self.user)
        self.assertEqual(self.client.get(self.url).json(), self.defaults)
        self.assertEqual(UserSettings.objects.get(user=self.user).updated_at, stored.updated_at)

    def test_first_write_and_partial_updates(self) -> None:
        """首次写入保留模型默认值，单字段修改不能覆盖另一个开关。"""
        expected = self.defaults.copy()
        for payload in (
            {"price_sync_enabled": False},
            {"fx_sync_enabled": False},
            {"price_sync_enabled": True, "fx_sync_enabled": True},
        ):
            expected.update(payload)
            response = self.client.patch(self.url, payload, content_type="application/json")
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.json(), expected)
            self.assertEqual(self.client.get(self.url).json(), expected)

    def test_other_user_and_anonymous(self) -> None:
        """请求不能读取别人失败的资产或替他人开启同步。"""
        other = User.objects.create_user("other", email="other@example.test")
        private = UserSettings.objects.create(
            user=other,
            price_sync_enabled=False,
            last_sync_failures=[
                {"code": "000834", "kind": "nav", "date": "2026-12-09", "reason": "缺失"}
            ],
        )
        url = f"{self.url}?user={other.pk}"
        self.assertEqual(self.client.get(url).json(), self.defaults)
        self.client.patch(url, {"fx_sync_enabled": False}, content_type="application/json")
        self.assertFalse(UserSettings.objects.get(user=self.user).fx_sync_enabled)
        self.assertEqual(UserSettings.objects.get(user=other).updated_at, private.updated_at)
        self.client.logout()
        self.assertEqual(self.client.get(self.url).status_code, 403)
        denied = self.client.patch(url, {"fx_sync_enabled": True}, content_type="application/json")
        self.assertEqual(denied.status_code, 403)
        self.assertFalse(UserSettings.objects.get(user=self.user).fx_sync_enabled)

    def test_reject_invalid_or_read_only_fields_before_writing(self) -> None:
        """拒绝空请求、非布尔值及附带用户或同步结果的写入。"""
        invalid_payloads: tuple[object, ...] = (
            {},
            [],
            {"fx_sync_enabled": None},
            {"fx_sync_enabled": 0},
            {"price_sync_enabled": "false"},
            {"price_sync_enabled": True, "user": self.user.pk},
            {"price_sync_enabled": True, "last_sync_failures": []},
            {"fx_sync_enabled": False, "fx_synced_at": None},
            {"price_synced_at": "2026-12-09T12:00:00+08:00"},
        )
        for invalid in invalid_payloads:
            with self.subTest(invalid=invalid):
                result = self.client.patch(self.url, invalid, content_type="application/json")
                self.assertEqual(result.status_code, 400)
        self.assertFalse(UserSettings.objects.exists())

    def test_sync_respects_changes_and_exposes_source_status(self) -> None:
        """已关闭的源不发请求，重新开启后任务的时间和失败项可读且受保护。"""
        day = date(2026, 12, 11)
        now = datetime(2026, 12, 12, 11, tzinfo=sources.SHANGHAI)
        Transaction.objects.create(
            user=self.user,
            asset=Asset.objects.create(code="510300", type="index"),
            channel=UserChannel.objects.create(user=self.user, name="测试"),
            type="buy",
            status="confirmed",
            venue="otc",
            trade_date=day,
            amount=10,
            shares=1,
        )
        sync = reverse("portfolio:asset-sync")
        self.client.patch(self.url, {"price_sync_enabled": False}, content_type="application/json")
        with (
            patch("portfolio.quotes.sync.timezone.now", return_value=now),
            patch.object(sources, "fund_prices") as prices,
            patch.object(sources, "usd_cny_rates", side_effect=sources.QuoteSourceError("断流")),
        ):
            result = self.client.post(sync).json()
        prices.assert_not_called()
        self.assertEqual(result["fx"], {"success": 0, "failed": 1})
        failures = [{"code": "USD/CNY", "kind": "fx", "date": day.isoformat(), "reason": "断流"}]
        failed = self.defaults | {"price_sync_enabled": False, "last_sync_failures": failures}
        self.assertEqual(self.client.get(self.url).json(), failed)
        updated = self.client.patch(
            self.url, {"price_sync_enabled": True}, content_type="application/json"
        )
        self.assertEqual(updated.json(), self.defaults | {"last_sync_failures": failures})
        with (
            patch("portfolio.quotes.sync.timezone.now", return_value=now),
            patch.object(
                sources,
                "fund_prices",
                side_effect=lambda a, k, days: dict.fromkeys(days, Decimal(2)),
            ),
            patch.object(sources, "usd_cny_rates", return_value={day: Decimal("6.680591")}),
        ):
            result = self.client.post(sync).json()
        self.assertEqual(result["price"], {"success": 1, "failed": 0, "failures": []})
        self.assertEqual(result["fx"], {"success": 1, "failed": 0})
        done = self.defaults | {"price_synced_at": now.isoformat(), "fx_synced_at": now.isoformat()}
        self.assertEqual(self.client.get(self.url).json(), done)
        self.client.patch(self.url, {"fx_sync_enabled": False}, content_type="application/json")
        self.assertEqual(self.client.get(self.url).json(), done | {"fx_sync_enabled": False})


class ConcurrentSettingsTests(TransactionTestCase):
    """两个 PostgreSQL 连接争抢同一用户的首条设置。"""

    def test_patch_racing_first_read_or_sync(self) -> None:
        """PATCH 等唯一键时，先插入的请求必须仍可检查用户外键并提交。"""
        settings_url = reverse("portfolio:settings")
        sync_url = reverse("portfolio:asset-sync")
        inserting = Event()

        def observe(execute: Callable[..., Any], sql: str, *args: Any) -> Any:
            if sql.startswith(f'INSERT INTO "{UserSettings._meta.db_table}"'):
                inserting.set()
            return execute(sql, *args)

        def update(user: User) -> int:
            try:
                client = APIClient()
                client.force_authenticate(user)
                with connection.execute_wrapper(observe):
                    return client.patch(
                        settings_url, {"price_sync_enabled": False}, format="json"
                    ).status_code
            finally:
                connections.close_all()

        for first in ("get", "sync"):
            with self.subTest(first=first), ThreadPoolExecutor(max_workers=1) as pool:
                inserting.clear()
                user = User.objects.create_user(first, email=f"{first}@example.test")
                client = APIClient()
                client.force_authenticate(user)
                # 先保留尚未提交的默认设置，让 PATCH 也走首次插入分支。
                with transaction.atomic():
                    if first == "get":
                        response = client.get(settings_url)
                    else:
                        with patch.object(
                            sources, "usd_cny_rates", side_effect=sources.QuoteSourceError("断流")
                        ):
                            response = client.post(sync_url)
                    self.assertEqual(response.status_code, 200)
                    pending = pool.submit(update, user)
                    self.assertTrue(inserting.wait(10), "PATCH 未尝试插入设置")
                self.assertEqual(pending.result(timeout=10), 200)
                saved = UserSettings.objects.get(user=user)
                self.assertFalse(saved.price_sync_enabled)
                self.assertTrue(saved.fx_sync_enabled)
                if first == "sync":
                    self.assertEqual(
                        [f["reason"] for f in saved.last_sync_failures or []], ["断流"]
                    )
