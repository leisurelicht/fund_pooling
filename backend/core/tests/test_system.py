"""核心应用的测试：健康检查、系统信息、SPA 入口、真实 IP 中间件。"""

import os
import runpy
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from django.contrib.auth.models import User
from django.db.utils import OperationalError
from django.http import HttpRequest, HttpResponse
from django.test import RequestFactory, SimpleTestCase, TestCase, override_settings
from drf_spectacular.generators import SchemaGenerator
from drf_spectacular.views import SpectacularRedocView, SpectacularSwaggerView
from rest_framework.test import APIRequestFactory

from core.middleware import RealIPMiddleware
from core.views import SpaView


def _noop_response(_request: HttpRequest) -> HttpResponse:
    """中间件测试用的占位下游处理器。"""
    return HttpResponse("ok")


class HealthApiTests(TestCase):
    """健康检查与系统信息接口。"""

    def test_health_returns_ok_with_database(self) -> None:
        """健康检查应返回 200 且数据库状态正常。"""
        response = self.client.get("/api/core/health/")
        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertEqual(payload["status"], "ok")
        self.assertEqual(payload["database"]["status"], "ok")

    def test_api_root_lists_endpoints(self) -> None:
        """API 根路径应列出已注册的接口，且地址指向真实路由。"""
        response = self.client.get("/api/core/")
        self.assertEqual(response.status_code, 200)
        endpoints = response.json()["endpoints"]
        # 以当前请求为基准拼相对路径会得到 /api/core/auth/...，这里断言真实地址
        self.assertTrue(endpoints["health"].endswith("/api/core/health/"))
        self.assertTrue(endpoints["login"].endswith("/api/auth/login/"))
        self.assertTrue(endpoints["admin"].endswith("/admin/"))

    def test_system_info_requires_auth(self) -> None:
        """系统信息接口不应匿名公开（会泄露版本栈与数据库信息）。"""
        response = self.client.get("/api/core/system/")
        self.assertEqual(response.status_code, 403)

    def test_system_info_for_admin(self) -> None:
        """管理员可以查看运行环境信息。"""
        root = User.objects.create_superuser("root", "root@example.com", "root-pass-12345")
        self.client.login(username="root", password="root-pass-12345")

        response = self.client.get("/api/core/system/", headers={"X-User-Id": str(root.pk)})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["database_engine"], "django.db.backends.postgresql")


class RealIPMiddlewareTests(TestCase):
    """反代转发头 → REMOTE_ADDR 的修正逻辑。"""

    def test_uses_cf_connecting_ip_from_loopback(self) -> None:
        """回环地址转发时，采用 Cloudflare 提供的真实客户端 IP。"""
        request = RequestFactory().get("/api/core/health/", REMOTE_ADDR="127.0.0.1")
        request.META["HTTP_CF_CONNECTING_IP"] = "203.0.113.7"
        RealIPMiddleware(_noop_response)(request)
        self.assertEqual(request.META["REMOTE_ADDR"], "203.0.113.7")

    def test_ignores_forwarded_header_from_public_client(self) -> None:
        """非回环来源的转发头不可信，避免伪造 IP 绕过限流。"""
        request = RequestFactory().get("/api/core/health/", REMOTE_ADDR="198.51.100.9")
        request.META["HTTP_CF_CONNECTING_IP"] = "203.0.113.7"
        RealIPMiddleware(_noop_response)(request)
        self.assertEqual(request.META["REMOTE_ADDR"], "198.51.100.9")

    def test_falls_back_to_x_forwarded_for(self) -> None:
        """没有 CF-Connecting-IP 时退回 X-Forwarded-For 的第一段。"""
        request = RequestFactory().get("/api/core/health/", REMOTE_ADDR="127.0.0.1")
        request.META["HTTP_X_FORWARDED_FOR"] = "203.0.113.7, 10.0.0.1"
        RealIPMiddleware(_noop_response)(request)
        self.assertEqual(request.META["REMOTE_ADDR"], "203.0.113.7")

    def test_ignores_invalid_ip(self) -> None:
        """非法 IP 值不应写进 REMOTE_ADDR。"""
        request = RequestFactory().get("/api/core/health/", REMOTE_ADDR="127.0.0.1")
        request.META["HTTP_CF_CONNECTING_IP"] = "not-an-ip"
        RealIPMiddleware(_noop_response)(request)
        self.assertEqual(request.META["REMOTE_ADDR"], "127.0.0.1")

    def test_health_hides_database_error_details(self) -> None:
        """数据库故障时不应把异常细节（主机名 / 用户名）返回给公网。"""
        with (
            patch(
                "core.views.connection.cursor",
                side_effect=OperationalError(
                    'connection to server at "db" failed: '
                    'password authentication failed for user "fund_pooling"'
                ),
            ),
            self.assertLogs("core.views", level="ERROR"),
        ):
            response = self.client.get("/api/core/health/")

        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.json()["database"]["error"], "database unavailable")
        self.assertNotIn("fund_pooling", response.content.decode())

    def test_unknown_api_path_is_404(self) -> None:
        """未定义的 API 路径应返回 404（不能落到 SPA）。"""
        response = self.client.get("/api/not-exists/")
        self.assertEqual(response.status_code, 404)


class SpaViewTests(TestCase):
    """SPA 入口（index.html）与 CSRF Cookie 下发。"""

    def test_returns_index_html_when_built(self) -> None:
        """前端已构建时应返回 index.html。"""
        with TemporaryDirectory() as tmp:
            index = Path(tmp) / "index.html"
            index.write_text("<html><body>spa</body></html>", encoding="utf-8")
            with override_settings(STATIC_ROOT=Path(tmp)):
                response = SpaView().get(RequestFactory().get("/"))

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["Content-Type"], "text/html; charset=utf-8")
        self.assertIn(b"spa", response.content)

    def test_initial_appearance_is_scoped_to_the_session(self) -> None:
        """禁止共享入口缓存，匿名访问和退出登录后不再带有上个账号的标识。"""
        account = User.objects.create_user("viewer", email="viewer@example.test")
        with TemporaryDirectory() as tmp, override_settings(STATIC_ROOT=Path(tmp)):
            (Path(tmp) / "index.html").write_text(
                '<html data-session-user=""></html>', encoding="utf-8"
            )
            self.assertContains(self.client.get("/settings"), 'data-session-user=""')
            self.client.force_login(account)
            response = self.client.get("/settings")
            self.assertContains(response, f'data-session-user="{account.pk}"')
            self.assertEqual(response["Cache-Control"], "private, no-store")
            self.assertIn("Cookie", response["Vary"])
            self.client.logout()
            self.assertContains(self.client.get("/"), 'data-session-user=""')

    def test_returns_503_when_index_missing(self) -> None:
        """前端未构建时应返回 503 并提示。"""
        with TemporaryDirectory() as tmp, override_settings(STATIC_ROOT=Path(tmp)):
            response = SpaView().get(RequestFactory().get("/"))

        self.assertEqual(response.status_code, 503)

    def test_sets_csrf_cookie(self) -> None:
        """SPA 入口应下发 csrftoken Cookie（登录 POST 需要）。"""
        response = self.client.get("/")
        self.assertIn("csrftoken", response.cookies)


class GunicornConfigTests(SimpleTestCase):
    """Gunicorn 配置的安全默认值。"""

    def test_forwarded_allow_ips_defaults_to_loopback(self) -> None:
        """默认只信任本机反代，避免直连客户端伪造 REMOTE_ADDR 绕过限流。"""
        config_path = Path(__file__).resolve().parents[2] / "gunicorn.conf.py"
        with patch.dict(os.environ):
            os.environ.pop("FORWARDED_ALLOW_IPS", None)
            config = runpy.run_path(str(config_path))

        self.assertEqual(config["forwarded_allow_ips"], "127.0.0.1,::1")


class ApiDocsTests(TestCase):
    """接口文档（drf-spectacular）：默认关闭，开启时不依赖公网 CDN。"""

    def test_docs_routes_absent_in_production_settings(self) -> None:
        """DJANGO_DEBUG=false 时文档路由必须不存在（子进程模拟生产启动）。

        URLconf 只在进程启动时求值一次，所以这里用子进程而不是 override_settings：
        后者改了 settings 也不会重新注册路由，测不出真实生产行为。
        """
        script = "\n".join(
            [
                "import django, os",
                "os.environ['DJANGO_DEBUG'] = 'false'",
                # 生产模式要求足够强的 SECRET_KEY，否则 settings 直接拒绝启动
                "os.environ['DJANGO_SECRET_KEY'] = 'x' * 40",
                "os.environ['DJANGO_SETTINGS_MODULE'] = 'config.settings'",
                "django.setup()",
                "from django.conf import settings",
                "from django.urls import Resolver404, resolve",
                "assert settings.DEBUG is False, 'DEBUG 未关闭'",
                "assert settings.API_DOCS_ENABLED is False, '文档开关未跟随 DEBUG'",
                "for url in ('/api/docs/', '/api/schema/', '/api/redoc/'):",
                "    try:",
                "        resolve(url)",
                "    except Resolver404:",
                "        continue",
                "    raise SystemExit('生产环境仍注册了文档路由: ' + url)",
            ]
        )
        result = subprocess.run(
            [sys.executable, "-c", script],
            cwd=Path(__file__).resolve().parents[2],
            capture_output=True,
            text=True,
            check=False,
        )

        self.assertEqual(result.returncode, 0, result.stderr)

    def test_schema_generation_covers_existing_endpoints(self) -> None:
        """schema 生成器能遍历现有接口并产出 OpenAPI 3 文档。"""
        schema = SchemaGenerator().get_schema(public=True)

        self.assertTrue(schema["openapi"].startswith("3."))
        self.assertIn("/api/core/health/", schema["paths"])
        self.assertIn("/api/auth/login/", schema["paths"])
        self.assertIn("/api/market-data/assets/", schema["paths"])
        self.assertIn("/api/portfolio/summary/", schema["paths"])
        self.assertEqual(set(schema["paths"]["/api/preferences/"]), {"get", "patch"})
        self.assertEqual(schema["paths"]["/api/preferences/"]["get"]["tags"], ["preferences"])
        self.assertEqual(set(schema["paths"]["/api/quote-sync/status/"]), {"get"})
        self.assertEqual(set(schema["paths"]["/api/quote-sync/"]), {"post"})
        self.assertNotIn("/api/portfolio/sync-status/", schema["paths"])
        self.assertNotIn("/api/portfolio/assets/sync/", schema["paths"])
        self.assertNotIn("/api/portfolio/settings/", schema["paths"])
        for path, method, tag in (
            ("data-management/stats", "get", "data-management"),
            ("data-management/clear", "post", "data-management"),
            ("analytics/performance", "get", "analytics"),
        ):
            route = schema["paths"][f"/api/{path}/"]
            self.assertEqual(set(route), {method})
            self.assertEqual(route[method]["tags"], [tag])
        self.assertNotIn("/api/portfolio/data/stats/", schema["paths"])
        self.assertNotIn("/api/portfolio/data/clear/", schema["paths"])
        self.assertIn("/api/snapshots/", schema["paths"])
        self.assertIn("/api/sips/", schema["paths"])
        self.assertIn("/api/sips/{id}/", schema["paths"])
        for endpoint, methods in {
            "": {"get", "post"},
            "transfer/": {"post"},
            "export/": {"get"},
            "holding-options/": {"get"},
            "entry-rate/": {"get"},
            "{id}/": {"get", "patch", "delete"},
            "{id}/confirm/": {"get", "post"},
            "{id}/void/": {"post"},
            "{id}/restore/": {"post"},
        }.items():
            route = schema["paths"][f"/api/transactions/{endpoint}"]
            self.assertEqual(set(route), methods)
            for operation in route.values():
                self.assertEqual(operation["tags"], ["transactions"])
            self.assertNotIn(f"/api/portfolio/transactions/{endpoint}", schema["paths"])
        self.assertNotIn("/api/portfolio/export/transactions/", schema["paths"])
        self.assertNotIn("/api/portfolio/sip-plans/", schema["paths"])
        self.assertIn("/api/snapshots/recalculate/", schema["paths"])
        self.assertNotIn("/api/portfolio/snapshots/", schema["paths"])
        self.assertNotIn("/api/portfolio/assets/", schema["paths"])
        self.assertNotIn("/api/portfolio/fx-rates/", schema["paths"])

    def test_schema_groups_endpoints_by_app(self) -> None:
        """文档按 app 分组（tag 默认取 /api 之后的第一段）。"""
        schema = SchemaGenerator().get_schema(public=True)

        self.assertEqual(schema["paths"]["/api/channels/"]["get"]["tags"], ["channels"])
        self.assertEqual(schema["paths"]["/api/snapshots/"]["get"]["tags"], ["snapshots"])
        self.assertEqual(schema["paths"]["/api/sips/"]["get"]["tags"], ["sips"])
        self.assertEqual(schema["paths"]["/api/auth/login/"]["post"]["tags"], ["auth"])
        self.assertEqual(
            schema["paths"]["/api/market-data/assets/"]["get"]["tags"], ["market-data"]
        )
        self.assertEqual(
            schema["paths"]["/api/market-data/fx-rates/"]["get"]["tags"], ["market-data"]
        )
        self.assertEqual(schema["paths"]["/api/portfolio/summary/"]["get"]["tags"], ["portfolio"])
        self.assertEqual(schema["paths"]["/api/quote-sync/status/"]["get"]["tags"], ["quote-sync"])
        self.assertEqual(schema["paths"]["/api/quote-sync/"]["post"]["tags"], ["quote-sync"])
        self.assertEqual(schema["paths"]["/api/core/health/"]["get"]["tags"], ["core"])

    def test_session_discovery_can_start_without_a_page_owner(self) -> None:
        """首次识别会话无需事先知道账号，已知编号时可以防止串号。"""
        operation = SchemaGenerator().get_schema(public=True)["paths"]["/api/auth/me/"]["get"]
        headers = [
            p for p in operation["parameters"] if p["in"] == "header" and p["name"] == "X-User-Id"
        ]
        self.assertEqual(len(headers), 1)
        self.assertFalse(headers[0].get("required", False))

    def test_schema_tag_order_puts_core_first(self) -> None:
        """Swagger UI 默认不排序 tag，顺序以 schema 里的 tags 数组为准。"""
        schema = SchemaGenerator().get_schema(public=True)

        self.assertEqual(
            [tag["name"] for tag in schema["tags"]],
            [
                "core",
                "auth",
                "preferences",
                "channels",
                "market-data",
                "snapshots",
                "sips",
                "transactions",
                "quote-sync",
                "portfolio",
                "data-management",
                "analytics",
            ],
        )

    def test_swagger_ui_uses_local_static_assets(self) -> None:
        """Swagger UI 的 JS / CSS 必须来自 sidecar 本地静态目录，不得引用公网 CDN。"""
        view = SpectacularSwaggerView.as_view(url="/api/schema/")
        response = view(APIRequestFactory().get("/api/docs/"))
        response.render()
        html = response.content.decode()

        self.assertIn("drf_spectacular_sidecar/swagger-ui-dist/", html)
        self.assertNotIn("cdn.jsdelivr.net", html)

    def test_redoc_uses_local_assets_only(self) -> None:
        """Redoc 页面同样不得外链任何资源，否则内网环境首屏会等待超时。"""
        view = SpectacularRedocView.as_view(url="/api/schema/")
        response = view(APIRequestFactory().get("/api/redoc/"))
        response.render()
        html = response.content.decode()

        self.assertIn("drf_spectacular_sidecar/redoc/", html)
        self.assertNotIn("fonts.googleapis.com", html)
        self.assertNotIn("fonts.gstatic.com", html)
