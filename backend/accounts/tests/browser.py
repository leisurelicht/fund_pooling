"""由 make test-e2e 单独运行，容器内的常规 Django 测试无需安装 Node 或浏览器。"""

import json
import os
import secrets
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory

from django.conf import settings
from django.contrib.auth.models import User
from django.test import LiveServerTestCase, override_settings

from channels.models import UserChannel
from preferences.models import UserPreferences
from snapshots.models import DailySnapshot, SnapshotRebuild

FRONTEND = settings.BASE_DIR.parent / "frontend"


@override_settings(
    GOOGLE_CLIENT_ID="",
    APPLE_CLIENT_ID="",
    SESSION_COOKIE_SECURE=False,
    CSRF_COOKIE_SECURE=False,
)
class SessionTabTests(LiveServerTestCase):
    """让多个标签页共用真实会话，检查浏览器交互和数据库里的最终结果。"""

    host = "127.0.0.1"

    @classmethod
    def setUpClass(cls) -> None:
        """按镜像的静态路径构建一次，由临时服务提供同源页面与 API。"""
        root = Path(cls.enterClassContext(TemporaryDirectory(prefix="fund-pooling-e2e-")))
        subprocess.run(
            [
                "npm",
                "run",
                "build",
                "--",
                "--outDir",
                str(root),
                "--emptyOutDir",
                "--logLevel",
                "warn",
            ],
            cwd=FRONTEND,
            env={**os.environ, "VITE_BASE": "/static/", "VITE_API_BASE": "/api"},
            check=True,
            timeout=120,
        )
        cls.enterClassContext(override_settings(STATIC_ROOT=root))
        super().setUpClass()

    def setUp(self) -> None:
        """每个场景使用两个独立账号，各放入一条易于辨认的私有渠道。"""
        self.password = secrets.token_urlsafe()
        self.accounts = []
        for name in ("alpha", "beta"):
            user = User.objects.create_user(
                name, email=f"{name}@example.invalid", password=self.password
            )
            channel = UserChannel.objects.create(
                user=user, name=f"private-{name}", type="bank", is_default=True
            )
            UserPreferences.objects.create(
                user=user, price_sync_enabled=False, fx_sync_enabled=False
            )
            self.accounts.append({"id": user.pk, "name": name, "channel": channel.name})

    def run_browser(self, scenario: str) -> None:
        """仅把测试库账号和随机端口传给浏览器，不使用运行中的开发服务。"""
        fixture = {
            "origin": self.live_server_url,
            "accounts": self.accounts,
            "password": self.password,
        }
        # 401、403 由浏览器逐项断言，后台请求意外出现的 5xx 也必须使测试失败。
        with self.assertNoLogs("django.request", level="ERROR"):
            subprocess.run(
                ["node", "tests/e2e/session-tabs.mjs", scenario],
                cwd=FRONTEND,
                input=json.dumps(fixture),
                text=True,
                check=True,
                timeout=120,
            )
        self.assertCountEqual(
            UserChannel.objects.values_list("user_id", "name", "is_default"),
            [(account["id"], account["channel"], True) for account in self.accounts],
        )
        self.assertEqual(UserPreferences.objects.filter(green_up=False).count(), 2)
        self.assertFalse(DailySnapshot.objects.exists())
        self.assertFalse(SnapshotRebuild.objects.exists())

    def test_broadcast_stops_idle_tabs(self) -> None:
        """正常通知应在退出后主动停用所有旧页，无需用户点击。"""
        self.run_browser("broadcast")

    def test_without_broadcast_rejects_old_actions(self) -> None:
        """禁用跨页通知后，逐个检查旧页的读取、写入、导出与退出。"""
        self.run_browser("no-broadcast")

    def test_lost_broadcast_rejects_old_actions(self) -> None:
        """浏览器成功创建通道但未投递消息时，仍依赖服务器逐次拦截。"""
        self.run_browser("lost-broadcast")

    def test_switch_during_bootstrap(self) -> None:
        """在 HTML 返回与脚本启动之间切换账号，首个请求仍须绑定原账号。"""
        self.run_browser("bootstrap")
