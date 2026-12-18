"""Verify page ownership before any authenticated API operation can reach the new session."""

from typing import Any

from django.contrib.auth.models import User
from django.test import Client, TestCase
from django.urls import resolve
from drf_spectacular.generators import SchemaGenerator

from channels.models import UserChannel
from market_data.models import FxRate

PUBLIC = {
    "/api/core/",
    "/api/core/health/",
    "/api/auth/csrf/",
    "/api/auth/config/",
    "/api/auth/login/",
    "/api/auth/apple/",
    "/api/auth/google/",
}
# 首次探测可以省略编号，传入后必须核对，由专门的用例覆盖。
SESSION_PROBE = "/api/auth/me/"


class SessionOwnerTests(TestCase):
    """模拟标签页保留甲的页面编号，浏览器已持有乙的会话和有效 CSRF。"""

    def setUp(self) -> None:
        """使用未附加默认账号的客户端，让漏传请求头的场景走真实权限检查。"""
        self.client = Client(enforce_csrf_checks=True)
        self.first = User.objects.create_user("first", email="first@example.com")
        self.second = User.objects.create_superuser("second", email="second@example.com")
        self.client.force_login(self.first)
        self.client.force_login(self.second)
        self.client.get("/api/auth/csrf/")
        self.csrf = {"X-CSRFToken": self.client.cookies["csrftoken"].value}
        self.stale = {**self.csrf, "X-User-Id": str(self.first.pk)}
        self.current = {**self.csrf, "X-User-Id": str(self.second.pk)}

    def test_every_protected_operation_checks_page_owner_before_dispatch(self) -> None:
        """新业务接口也要拒绝无编号和旧页面，不能靠参数无效、找不到对象或 CSRF 失败通过。"""
        paths = SchemaGenerator().get_schema(public=True)["paths"]
        for path, operations in paths.items():
            if path in PUBLIC or path == SESSION_PROBE:
                continue
            for method, operation in operations.items():
                if method not in {"get", "post", "put", "patch", "delete"}:
                    continue
                with self.subTest(path=path, method=method):
                    self.assert_protected_operation(path, method, operation)

    def test_session_probe_only_allows_discovery_when_owner_is_omitted(self) -> None:
        """首次查询与乙的页面能读取乙，甲的旧编号和空请求头都不能退回首次查询。"""
        for headers in ({}, {"X-User-Id": str(self.second.pk)}):
            with self.subTest(owner=headers.get("X-User-Id")):
                response = self.client.get(SESSION_PROBE, headers=headers)
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.json()["user"]["id"], self.second.pk)

        for owner in (str(self.first.pk), "", f"{self.first.pk}, {self.second.pk}"):
            with self.subTest(owner=owner):
                response = self.client.get(SESSION_PROBE, headers={"X-User-Id": owner})
                self.assertEqual(response.status_code, 403)
                self.assertEqual(response.json().get("code"), "session_user_changed")
                self.assertNotIn("user", response.json())
                self.assertNotIn(self.second.username.encode(), response.content)

    def test_session_end_invalidates_the_previous_page(self) -> None:
        """浏览器已退出登录时，带原编号的旧页面也要停止展示与操作。"""
        self.assertEqual(
            self.client.post("/api/auth/logout/", headers=self.current).status_code, 204
        )
        for url in ("/api/channels/", SESSION_PROBE):
            response = self.client.get(url, headers=self.current)
            self.assertEqual(response.status_code, 403)
            self.assertEqual(response.json().get("code"), "session_user_changed")
        self.assertEqual(self.client.get(SESSION_PROBE).status_code, 401)

    def test_metadata_and_admin_permissions(self) -> None:
        """同源的 HEAD、OPTIONS 也要核对账号，正确编号不会授予额外管理权限。"""
        for path in ("/api/channels/", "/api/market-data/fx-rates/", "/api/auth/logout/"):
            self.assertEqual(self.client.options(path, headers=self.stale).status_code, 403)
            self.assertEqual(self.client.options(path, headers=self.current).status_code, 200)
        self.assertEqual(self.client.head("/api/channels/", headers=self.stale).status_code, 403)
        self.client.force_login(self.first)
        response = self.client.get("/api/core/system/", headers=self.stale)
        self.assertEqual(response.status_code, 403)
        self.assertNotEqual(response.json().get("code"), "session_user_changed")

    def assert_protected_operation(self, path: str, method: str, operation: dict[str, Any]) -> None:
        """让路由参数符合转换器格式，使每个测试实际到达对应的视图。"""
        params = operation.get("parameters", [])
        for param in params:
            if param["in"] == "path":
                value = "1"
                if param["schema"].get("format") == "uuid":
                    value = "00000000-0000-4000-8000-000000000001"
                path = path.replace("{" + param["name"] + "}", value)
        self.assertNotIn("{", path)
        resolve(path)
        for headers in (self.csrf, self.stale):
            response = self.client.generic(
                method.upper(), path, "{}", "application/json", headers=headers
            )
            self.assertEqual(response.status_code, 403)
            self.assertEqual(response.json().get("code"), "session_user_changed")
        owners = [p for p in params if p["in"] == "header" and p["name"] == "X-User-Id"]
        self.assertEqual(len(owners), 1)
        self.assertTrue(owners[0].get("required"))

    def test_responses_cannot_be_reused_by_another_tab(self) -> None:
        """同一会话 Cookie 可被两个页面共享，成功与拒绝结果都不允许复用。"""
        for url, headers, status in (
            (SESSION_PROBE, self.csrf, 200),
            (SESSION_PROBE, self.stale, 403),
            ("/api/channels/", self.current, 200),
            ("/api/channels/", self.stale, 403),
            ("/api/market-data/assets/", self.current, 200),
            ("/api/transactions/export/", self.current, 200),
        ):
            with self.subTest(url=url, status=status):
                response = self.client.get(url, headers=headers)
                self.assertEqual(response.status_code, status)
                self.assertIn("private", response["Cache-Control"])
                self.assertIn("no-store", response["Cache-Control"])

    def test_rejected_browser_request_does_not_render_current_username(self) -> None:
        """开发环境直接打开 URL 时，拒绝页面也不能带出新账号的导航栏。"""
        for accept, status in (("text/html, */*;q=0.8", 403), ("text/html", 406)):
            headers = {**self.stale, "Accept": accept}
            response = self.client.get("/api/channels/", headers=headers)
            self.assertEqual(response.status_code, status)
            self.assertNotIn(self.second.username.encode(), response.content)
            self.assertEqual(response["Content-Type"], "application/json")

    def test_invalid_headers_cannot_read_or_post_into_current_book(self) -> None:
        """拒绝空值、重复值和错误编号，携带正确账号时仍检查 CSRF。"""
        url = "/api/channels/"
        data = {"name": "测试渠道", "type": "bank"}
        for value in ("", "null", "0", f"{self.first.pk}, {self.second.pk}"):
            headers = {**self.csrf, "X-User-Id": value}
            self.assertEqual(self.client.get(url, headers=headers).status_code, 403)
            self.assertEqual(self.client.post(url, data, headers=headers).status_code, 403)
        # 旧页能读到乙的有效 CSRF Cookie。只有编号不符才应触发页面停用。
        stale = self.client.post(url, data, headers=self.stale)
        self.assertEqual(stale.status_code, 403)
        self.assertEqual(stale.json().get("code"), "session_user_changed")
        missing_csrf = self.client.post(url, data, headers={"X-User-Id": str(self.second.pk)})
        self.assertEqual(missing_csrf.status_code, 403)
        self.assertNotEqual(missing_csrf.json().get("code"), "session_user_changed")
        self.assertFalse(UserChannel.objects.exists())
        self.assertEqual(self.client.post(url, data, headers=self.current).status_code, 201)
        self.assertEqual(UserChannel.objects.get().user_id, self.second.pk)

    def test_stale_quote_write_and_logout_leave_current_session_intact(self) -> None:
        """旧页面不能再改动会触发快照更新的共享行情，也不能退出新会话。"""
        url = "/api/market-data/fx-rates/"
        data = {"date": "2025-01-02", "base": "USD", "quote": "CNY", "rate": "7.12"}
        for headers in (self.csrf, self.stale):
            self.assertEqual(self.client.post(url, data, headers=headers).status_code, 403)
            self.assertEqual(
                self.client.post("/api/auth/logout/", headers=headers).status_code, 403
            )
        self.assertFalse(FxRate.objects.filter(date=data["date"], base="USD").exists())
        me = self.client.get(SESSION_PROBE, headers=self.current)
        self.assertEqual(me.status_code, 200)
        self.assertEqual(me.json()["user"]["id"], self.second.pk)
        self.assertEqual(self.client.post(url, data, headers=self.current).status_code, 200)
        for _ in range(2):
            response = self.client.post("/api/auth/logout/", headers=self.current)
            self.assertEqual(response.status_code, 204)
        self.assertEqual(self.client.get(SESSION_PROBE).status_code, 401)
