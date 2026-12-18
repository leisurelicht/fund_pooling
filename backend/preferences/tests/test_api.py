"""用户偏好的隔离、部分更新和并发写入。"""

from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

from django.contrib.auth.models import User
from django.db import IntegrityError, connections, transaction
from django.test import TestCase, TransactionTestCase
from django.urls import reverse
from rest_framework.test import APIClient

from core.tests.clients import open_page
from preferences.models import UserPreferences


class PreferencesTests(TestCase):
    """偏好跟随账号，首次修改前无需保存记录。"""

    defaults: dict[str, object] = {
        "price_sync_enabled": True,
        "fx_sync_enabled": True,
        "theme": "system",
        "green_up": False,
    }

    def setUp(self) -> None:
        """创建两个登录用户。"""
        self.user = User.objects.create_user("reader", email="reader@example.test")
        self.other = User.objects.create_user("other", email="other@example.test")
        open_page(self.client, self.user)
        self.url = reverse("preferences:preferences")

    def test_defaults_without_writes(self) -> None:
        """仅浏览页面时使用模型默认值，避免每次登录写库。"""
        self.assertEqual(self.url, "/api/preferences/")
        response = self.client.get(self.url)
        self.assertEqual(response.json(), self.defaults)
        self.assertIn("no-store", response.headers["Cache-Control"])
        self.assertFalse(UserPreferences.objects.exists())

    def test_partial_writes_and_second_device(self) -> None:
        """跨客户端读取相同账号，两端仅保存提交的字段。"""
        expected = self.defaults.copy()
        second = APIClient()
        open_page(second, self.user)
        for values in (
            {"price_sync_enabled": False},
            {"theme": "dark", "green_up": True},
            {"fx_sync_enabled": False},
            {"price_sync_enabled": True, "fx_sync_enabled": True},
            {"theme": "light"},
            {"green_up": False, "theme": "system"},
        ):
            expected.update(values)
            saved = self.client.patch(
                self.url, values, content_type="application/json", HTTP_X_USER_ID=str(self.user.pk)
            )
            self.assertEqual(saved.status_code, 200)
            self.assertEqual(saved.json(), expected)
            self.assertEqual(second.get(self.url).json(), expected)
        self.assertEqual(UserPreferences.objects.count(), 1)
        self.assertEqual(self.user.preferences.theme, "system")

    def test_account_isolation_and_old_tab(self) -> None:
        """URL 或请求头不能指定归属，失效的页面不能误写新会话。"""
        private = UserPreferences.objects.create(user=self.other, theme="dark")
        url = f"{self.url}?user={self.other.pk}"
        self.assertEqual(self.client.get(url).json(), self.defaults)
        self.client.patch(url, {"fx_sync_enabled": False}, content_type="application/json")
        self.assertFalse(self.user.preferences.fx_sync_enabled)
        self.assertEqual(
            UserPreferences.objects.get(user=self.other).updated_at, private.updated_at
        )
        open_page(self.client, self.other)
        stale = {"X-User-Id": str(self.user.pk)}
        self.assertEqual(self.client.get(url, headers=stale).status_code, 403)
        response = self.client.patch(
            self.url, {"theme": "light"}, content_type="application/json", headers=stale
        )
        self.assertEqual(response.status_code, 403)
        self.assertEqual(self.client.get(self.url).json(), self.defaults | {"theme": "dark"})
        self.client.logout()
        self.assertEqual(self.client.get(self.url).status_code, 403)
        self.assertEqual(
            self.client.patch(
                self.url, {"theme": "system"}, content_type="application/json"
            ).status_code,
            403,
        )

    def test_reject_invalid_or_read_only_fields_before_writing(self) -> None:
        """拒绝空请求、非布尔值及附带用户或同步结果的写入。"""
        invalid_payloads: tuple[object, ...] = (
            {},
            {"theme": None},
            {"theme": "DEFAULT"},
            {"theme": ["system"]},
            {"green_up": "true"},
            {"green_up": 1},
            {"user_id": self.other.pk, "theme": "dark"},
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
        self.assertFalse(UserPreferences.objects.exists())

    def test_db_constraints_and_owner_lifecycle(self) -> None:
        """数据库保证用户唯一和主题合法，删除账号时级联删除偏好。"""
        row = UserPreferences.objects.create(user=self.user)
        with self.assertRaises(IntegrityError), transaction.atomic():
            UserPreferences.objects.create(user=self.user)
        with self.assertRaises(IntegrityError), transaction.atomic():
            UserPreferences.objects.filter(pk=row.pk).update(theme="invalid")
        self.user.delete()
        self.assertFalse(UserPreferences.objects.exists())


class ConcurrentPreferencesTests(TransactionTestCase):
    """两个 PostgreSQL 连接同时提交第一份偏好。"""

    def test_concurrent_partial_updates(self) -> None:
        """外观和同步开关并发提交也应共同保留。"""
        user = User.objects.create_user("sync", email="sync@example.test")
        barrier = Barrier(2)

        def patch(values: dict[str, object]) -> int:
            try:
                client = APIClient()
                open_page(client, user)
                barrier.wait(timeout=10)
                return client.patch(
                    reverse("preferences:preferences"), values, format="json"
                ).status_code
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=2) as pool:
            outcomes = pool.map(patch, [{"price_sync_enabled": False}, {"theme": "dark"}])
            self.assertEqual(list(outcomes), [200, 200])
        saved = UserPreferences.objects.get(user=user)
        self.assertEqual(saved.theme, "dark")
        self.assertFalse(saved.price_sync_enabled)
        self.assertTrue(saved.fx_sync_enabled)
