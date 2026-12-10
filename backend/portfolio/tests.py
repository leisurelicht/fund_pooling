"""持仓域的测试：交易日历与渠道接口。"""

import datetime as dt
import json
from decimal import Decimal
from typing import Any

from django.contrib.auth.models import User
from django.test import SimpleTestCase, TestCase
from django.urls import reverse

from portfolio.domain import CalendarExpiredError, is_trading_day
from portfolio.models import Asset, Channel, Transaction


class TradingDayTests(SimpleTestCase):
    """交易日历：CN 走数据包，US 按 NYSE 规则。"""

    def test_weekend_is_not_trading_day(self) -> None:
        """周六 / 周日两个市场都休市。"""
        for date in (dt.date(2026, 4, 4), dt.date(2026, 4, 5)):
            with self.subTest(date=date):
                self.assertFalse(is_trading_day("CN", date))
                self.assertFalse(is_trading_day("US", date))

    def test_cn_holiday_and_workday(self) -> None:
        """元旦休市，节后第一个工作日开市。"""
        self.assertFalse(is_trading_day("CN", dt.date(2026, 1, 1)))
        self.assertTrue(is_trading_day("CN", dt.date(2026, 1, 5)))

    def test_us_holidays(self) -> None:
        """独立日观察日、感恩节、Good Friday 都休市。"""
        cases = {
            dt.date(2026, 7, 3): "独立日观察日",
            dt.date(2026, 11, 26): "感恩节",
            dt.date(2026, 4, 3): "Good Friday",
        }
        for date, label in cases.items():
            with self.subTest(holiday=label):
                self.assertFalse(is_trading_day("US", date))

    def test_us_regular_weekday(self) -> None:
        """普通工作日开市（Good Friday 前一天）。"""
        self.assertTrue(is_trading_day("US", dt.date(2026, 4, 2)))

    def test_unknown_market_falls_back_to_cn(self) -> None:
        """未知市场按 CN 规则处理。"""
        self.assertFalse(is_trading_day("XX", dt.date(2026, 1, 1)))

    def test_expired_calendar_raises(self) -> None:
        """数据包不覆盖的年份必须明确失败，不能当交易日。"""
        with self.assertRaises(CalendarExpiredError):
            is_trading_day("CN", dt.date(2099, 1, 5))


class ChannelApiTests(TestCase):
    """渠道接口：默认渠道互斥、归档顺延与删除引用检查。"""

    def setUp(self) -> None:
        """登录一个普通用户。"""
        self.user = User.objects.create_user(
            "tester", email="tester@example.com", password="pw-123456"
        )
        self.client.force_login(self.user)
        self.list_url = reverse("portfolio:channel-list")

    def create_channel(self, name: str) -> dict[str, Any]:
        """通过接口新建渠道并返回响应体。"""
        response = self.client.post(self.list_url, {"name": name, "type": "third_party"})
        self.assertEqual(response.status_code, 201, response.content)
        return response.json()

    def detail_url(self, channel_id: int) -> str:
        """渠道详情地址。"""
        return reverse("portfolio:channel-detail", args=[channel_id])

    def patch_channel(self, channel_id: int, payload: dict[str, Any]) -> Any:
        """以 JSON 方式 PATCH 渠道，返回响应。"""
        return self.client.patch(
            self.detail_url(channel_id),
            json.dumps(payload),
            content_type="application/json",
        )

    def test_first_channel_becomes_default(self) -> None:
        """第一个渠道自动成为默认。"""
        self.assertTrue(self.create_channel("支付宝")["is_default"])

    def test_setting_default_clears_previous(self) -> None:
        """设新默认时自动取消旧默认。"""
        first = self.create_channel("支付宝")
        second = self.create_channel("天天基金")

        response = self.patch_channel(second["id"], {"is_default": True})

        self.assertEqual(response.status_code, 200, response.content)
        self.assertFalse(Channel.objects.get(pk=first["id"]).is_default)
        self.assertTrue(Channel.objects.get(pk=second["id"]).is_default)

    def test_archive_via_patch(self) -> None:
        """归档可以通过 PATCH 切换。"""
        channel = self.create_channel("支付宝")

        response = self.patch_channel(channel["id"], {"is_archived": True})

        self.assertEqual(response.status_code, 200, response.content)
        self.assertTrue(Channel.objects.get(pk=channel["id"]).is_archived)

    def test_archiving_default_reassigns(self) -> None:
        """归档默认渠道时，默认顺延给创建时间最早的非归档渠道。"""
        first = self.create_channel("支付宝")
        second = self.create_channel("天天基金")

        response = self.patch_channel(first["id"], {"is_archived": True})

        self.assertEqual(response.status_code, 200, response.content)
        self.assertFalse(response.json()["is_default"], "响应体也要反映顺延结果")
        archived = Channel.objects.get(pk=first["id"])
        self.assertTrue(archived.is_archived)
        self.assertFalse(archived.is_default)
        self.assertTrue(Channel.objects.get(pk=second["id"]).is_default)

    def test_archiving_last_channel_leaves_no_default(self) -> None:
        """只剩归档渠道时没有默认；取消归档后重新成为默认。"""
        channel = self.create_channel("支付宝")

        self.patch_channel(channel["id"], {"is_archived": True})
        archived = Channel.objects.get(pk=channel["id"])
        self.assertFalse(archived.is_default)

        response = self.patch_channel(channel["id"], {"is_archived": False})

        self.assertEqual(response.status_code, 200, response.content)
        self.assertTrue(response.json()["is_default"], "取消归档后响应体应立即变成默认")
        self.assertTrue(Channel.objects.get(pk=channel["id"]).is_default)

    def test_cannot_set_archived_channel_as_default(self) -> None:
        """已归档的渠道不能设为默认，旧默认保持不变。"""
        first = self.create_channel("支付宝")
        second = self.create_channel("天天基金")
        self.patch_channel(second["id"], {"is_archived": True})

        response = self.patch_channel(second["id"], {"is_default": True})

        self.assertEqual(response.status_code, 400)
        self.assertIn("已归档", response.json()["is_default"][0])
        self.assertTrue(Channel.objects.get(pk=first["id"]).is_default)

    def test_cannot_unset_default_directly(self) -> None:
        """默认渠道不能直接取消，避免出现没有默认渠道的状态。"""
        first = self.create_channel("支付宝")

        response = self.patch_channel(first["id"], {"is_default": False})

        self.assertEqual(response.status_code, 400)
        self.assertIn("其他渠道", response.json()["is_default"][0])
        self.assertTrue(Channel.objects.get(pk=first["id"]).is_default)

    def test_delete_referenced_channel_returns_409(self) -> None:
        """有交易引用的渠道不能删除，返回 409。"""
        channel = self.create_channel("支付宝")
        asset = Asset.objects.create(
            code="000001", name="测试基金", type="mix", currency="CNY", market="CN"
        )
        Transaction.objects.create(
            user=self.user,
            asset=asset,
            channel=Channel.objects.get(pk=channel["id"]),
            type=Transaction.Type.BUY,
            venue=Transaction.Venue.OTC,
            trade_date=dt.date(2026, 12, 1),
            amount=Decimal("100"),
            shares=Decimal("10"),
        )

        response = self.client.delete(self.detail_url(channel["id"]))

        self.assertEqual(response.status_code, 409)
        self.assertIn("只能归档", response.json()["detail"])

    def test_delete_default_channel_reassigns(self) -> None:
        """删除默认渠道后，默认顺延给最早的非归档渠道。"""
        first = self.create_channel("支付宝")
        second = self.create_channel("天天基金")

        response = self.client.delete(self.detail_url(first["id"]))

        self.assertEqual(response.status_code, 204)
        self.assertTrue(Channel.objects.get(pk=second["id"]).is_default)
