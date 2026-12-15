"""持仓域的测试：交易日历、渠道接口与持仓重放。"""

import datetime as dt
import json
from decimal import Decimal
from typing import Any
from unittest.mock import patch

from django.contrib.auth.models import User
from django.test import SimpleTestCase, TestCase
from django.urls import reverse

from portfolio.domain import CalendarExpiredError, is_trading_day
from portfolio.domain.position import calculate_positions
from portfolio.management.commands.settle_snapshot import Command
from portfolio.models import Asset, AssetPrice, Channel, DailySnapshot, FxRate, SIPPlan, Transaction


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

    def test_coverage_and_weekday_fallback(self) -> None:
        """2027 年合法假日与周末补班仍休市；2028 年周末和工作日均报告降级。"""
        for iso, expected in (
            ("2027-02-05", (False, False)),
            ("2027-02-14", (False, False)),
            ("2027-02-15", (True, False)),
            ("2027-12-31", (True, False)),
            ("2028-01-01", (False, True)),
            ("2028-01-02", (False, True)),
            ("2028-01-03", (True, True)),
        ):
            with self.subTest(iso=iso):
                self.assertEqual(
                    is_trading_day("CN", dt.date.fromisoformat(iso), with_status=True), expected
                )
        holiday = dt.date(2028, 1, 17)  # NYSE 的 MLK Day 不受国内日历降级影响。
        self.assertEqual(is_trading_day("CN", holiday, with_status=True), (True, True))
        self.assertEqual(is_trading_day("US", holiday, with_status=True), (False, False))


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

    def test_list_keeps_first_default_and_excludes_other_books(self) -> None:
        """按默认优先再按名称排序，其他用户的渠道不影响列表和默认。"""
        other = User.objects.create_user("other", email="other@example.com")
        Channel.objects.create(user=other, name="另一账本", type="bank", is_default=True)
        self.assertEqual(self.client.get(self.list_url).json()["count"], 0)
        first = self.create_channel("支付宝")
        second = self.create_channel("天天基金")
        self.assertTrue(first["is_default"])
        self.assertFalse(second["is_default"])
        data = self.client.get(self.list_url).json()
        self.assertEqual(data["results"], [first, second])
        self.assertEqual(data["count"], 2)
        self.assertIsNone(data["next"])
        self.assertIsNone(data["previous"])

    def test_archived_names_can_be_reused_and_paginated(self) -> None:
        """同名归档渠道仍能分页查看，兼容录入下拉框使用的 1/0 筛选。"""
        first = self.create_channel("Z")
        old = self.create_channel("A")
        self.patch_channel(old["id"], {"is_archived": True})
        new = self.create_channel("A")
        self.assertNotEqual(old["id"], new["id"])
        for flag in ({}, {"include_archived": "1"}, {"include_archived": "true"}):
            params = {**flag, "page_size": "2"}
            start = self.client.get(self.list_url, params).json()
            end = self.client.get(self.list_url, {**params, "page": "2"}).json()
            self.assertEqual(start["count"], 3)
            self.assertEqual(start["results"], [first, {**old, "is_archived": True}])
            self.assertEqual(end["results"], [new])
            self.assertIn("page=2", start["next"])
            self.assertIsNotNone(end["previous"])
        for value in ("0", "false"):
            active = self.client.get(self.list_url, {"include_archived": value}).json()
            self.assertEqual(active["results"], [first, new])

    def test_channel_types_name_limit_and_page_size(self) -> None:
        """四种渠道类型可用，名称必填且至多 64 个字符，分页遵守账本上限。"""
        for kind in ("third_party", "bank", "broker", "direct"):
            data = {"name": kind * 2, "type": kind}
            response = self.client.post(self.list_url, data)
            self.assertEqual(response.status_code, 201)
            self.assertEqual(response.json()["type"], kind)
        self.assertEqual(self.create_channel("基" * 64)["name"], "基" * 64)
        for name, kind in ((" ", "bank"), ("基" * 65, "bank"), ("基金", "other")):
            response = self.client.post(self.list_url, {"name": name, "type": kind})
            self.assertEqual(response.status_code, 400)
        Channel.objects.bulk_create(
            [Channel(user=self.user, name=str(i), type="bank") for i in range(100)]
        )
        default = self.client.get(self.list_url).json()
        maximum = self.client.get(self.list_url, {"page_size": "200"}).json()
        self.assertEqual(default["count"], 105)
        self.assertEqual(len(default["results"]), 20)
        self.assertEqual(len(maximum["results"]), 100)

    def test_setting_default_clears_previous(self) -> None:
        """设新默认时自动取消旧默认。"""
        first = self.create_channel("支付宝")
        second = self.create_channel("天天基金")

        response = self.patch_channel(second["id"], {"is_default": True})

        self.assertEqual(response.status_code, 200, response.content)
        self.assertFalse(Channel.objects.get(pk=first["id"]).is_default)
        self.assertTrue(Channel.objects.get(pk=second["id"]).is_default)

    def test_rename_archive_and_restore_keep_ledger_reference(self) -> None:
        """改名不改变渠道 ID，归档后流水仍能显示，恢复后不会抢走已有默认。"""
        first = self.create_channel("支付宝")
        second = self.create_channel("天天基金")
        order = Transaction.objects.create(
            user=self.user,
            channel_id=first["id"],
            asset=Asset.objects.create(code="A", name="测试基金", type="mix"),
            type="buy",
            venue="otc",
            trade_date=dt.date(2026, 12, 1),
            amount=Decimal("100"),
        )
        renamed = self.patch_channel(first["id"], {"name": "支付宝基金"})
        self.assertEqual(renamed.json(), {**first, "name": "支付宝基金", "is_used": True})
        self.assertEqual(self.patch_channel(first["id"], {"name": " "}).status_code, 400)
        self.assertEqual(self.patch_channel(second["id"], {"is_default": True}).status_code, 200)
        archived = self.patch_channel(first["id"], {"is_archived": True})
        self.assertTrue(archived.json()["is_archived"])
        active = self.client.get(self.list_url, {"include_archived": "0"}).json()["results"]
        self.assertEqual(active, [{**second, "is_default": True}])
        history = self.client.get(reverse("portfolio:transaction-create")).json()["results"]
        self.assertEqual(len(history), 1)
        self.assertEqual(history[0]["id"], order.id)
        self.assertEqual(history[0]["channel_id"], first["id"])
        self.assertEqual(history[0]["channel_name"], "支付宝基金")
        restored = self.patch_channel(first["id"], {"is_archived": False})
        self.assertEqual(restored.json(), {**renamed.json(), "is_default": False})
        self.assertTrue(Channel.objects.get(pk=second["id"]).is_default)

    def test_channel_patch_cannot_modify_another_book(self) -> None:
        """拒绝跨账本改名、设默认和归档，两个账本的默认渠道都保持不变。"""
        first = self.create_channel("支付宝")
        other = User.objects.create_user("other", email="other@example.com")
        outside = Channel.objects.create(user=other, name="支付宝", type="bank", is_default=True)
        for change in ({"name": "其他"}, {"is_default": True}, {"is_archived": True}):
            self.assertEqual(self.patch_channel(outside.pk, change).status_code, 404)
        outside.refresh_from_db()
        self.assertEqual(outside.name, "支付宝")
        self.assertFalse(outside.is_archived)
        self.assertTrue(outside.is_default)
        self.assertTrue(Channel.objects.get(pk=first["id"]).is_default)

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

    def test_channel_usage_is_read_only_and_includes_all_history(self) -> None:
        """同名渠道按 ID 检查引用，作废交易和已结束计划仍保留引用。"""
        asset = Asset.objects.create(code="REF", type="index")
        original = self.create_channel("银行")
        self.assertFalse(original["is_used"])
        Transaction.objects.create(
            user=self.user,
            channel_id=original["id"],
            asset=asset,
            type="buy",
            venue="otc",
            trade_date=dt.date(2026, 1, 5),
            amount=100,
            status="voided",
        )
        used = [original["id"]]
        for plan_status in ("active", "paused", "ended"):
            channel = self.create_channel("银行")
            SIPPlan.objects.create(
                user=self.user,
                channel_id=channel["id"],
                asset=asset,
                amount=100,
                frequency="daily",
                start_date=dt.date(2026, 1, 5),
                status=plan_status,
            )
            used.append(channel["id"])
        empty = self.create_channel("银行")
        patched = self.patch_channel(used[-1], {"is_archived": True, "is_used": False})
        self.assertTrue(patched.json()["is_used"])
        # Session、用户、分页总数和带两个 EXISTS 的列表查询，与行数无关。
        with self.assertNumQueries(4):
            rows = self.client.get(self.list_url).json()["results"]
        self.assertEqual([row["id"] for row in rows if row["is_used"]], used)
        for channel_id in used:
            url = self.detail_url(channel_id)
            self.assertTrue(self.client.get(url).json()["is_used"])
            rejected = self.client.delete(url)
            self.assertEqual(rejected.status_code, 409)
            self.assertIn("只能归档", rejected.json()["detail"])
        self.assertEqual(self.client.delete(self.detail_url(empty["id"])).status_code, 204)
        self.assertTrue(Channel.objects.get(pk=original["id"]).is_default)

    def test_channel_delete_checks_owner_and_skips_archived_when_promoting(self) -> None:
        """删除限本账本，顺延跳过归档项，创建时间相同时按 ID 选取。"""
        first = self.create_channel("默认")
        archived = self.create_channel("归档")
        self.patch_channel(archived["id"], {"is_archived": True})
        earlier = self.create_channel("Z")
        later = self.create_channel("A")
        created = Channel.objects.get(pk=earlier["id"]).created_at
        Channel.objects.filter(pk=later["id"]).update(created_at=created)
        url = self.detail_url(first["id"])
        self.client.logout()
        self.assertEqual(self.client.delete(url).status_code, 403)
        other = User.objects.create_user("other", email="other@example.com")
        self.client.force_login(other)
        outside = self.create_channel("默认")
        self.assertEqual(self.client.delete(url).status_code, 404)
        self.client.force_login(self.user)
        self.assertEqual(self.client.delete(url).status_code, 204)
        self.assertEqual(self.client.delete(url).status_code, 404)
        rows = self.client.get(self.list_url).json()["results"]
        self.assertEqual(rows[0], {**earlier, "is_default": True})
        self.assertTrue(Channel.objects.get(pk=outside["id"]).is_default)
        self.assertEqual(self.client.delete(self.detail_url(archived["id"])).status_code, 204)
        self.assertTrue(Channel.objects.get(pk=earlier["id"]).is_default)

    def test_delete_default_channel_reassigns(self) -> None:
        """删除默认渠道后，默认顺延给最早的非归档渠道。"""
        first = self.create_channel("支付宝")
        second = self.create_channel("天天基金")

        response = self.client.delete(self.detail_url(first["id"]))

        self.assertEqual(response.status_code, 204)
        self.assertTrue(Channel.objects.get(pk=second["id"]).is_default)


# ---------------------------------------------------------------------------
# 持仓重放测试
# ---------------------------------------------------------------------------


class PositionReplayTests(TestCase):
    """``calculate_positions`` 纯函数测试：覆盖所有交易类型与边界条件。"""

    user: User
    cn_asset: Asset
    us_asset: Asset
    channel: Channel
    venue_otc: str
    venue_exchange: str

    @classmethod
    def setUpTestData(cls) -> None:
        """创建共享的用户、资产、渠道与价格/汇率数据。"""
        cls.user = User.objects.create_user(
            "holder", email="holder@example.com", password="pw-123456"
        )
        cls.cn_asset = Asset.objects.create(
            code="000001", name="测试基金", type="mix", currency="CNY", market="CN"
        )
        cls.us_asset = Asset.objects.create(
            code="SP500", name="标普500", type="index", currency="USD", market="US"
        )
        cls.channel = Channel.objects.create(
            user=cls.user, name="支付宝", type="third_party", is_default=True
        )
        cls.venue_otc = Transaction.Venue.OTC
        cls.venue_exchange = Transaction.Venue.EXCHANGE

    def setUp(self) -> None:
        """Value the fixture at its stated date, independently of the system clock."""
        self.enterContext(
            patch(
                "portfolio.domain.position.timezone.localdate", return_value=dt.date(2026, 12, 10)
            )
        )

    # -- helpers --

    def _tx(self, **overrides: Any) -> Transaction:
        """创建一个已确认交易，默认值全部提供。"""
        defaults: dict[str, Any] = {
            "user": self.user,
            "asset": self.cn_asset,
            "channel": self.channel,
            "type": Transaction.Type.BUY,
            "venue": self.venue_otc,
            "trade_date": dt.date(2026, 12, 1),
            "amount": Decimal("1000.00"),
            "fx_rate": Decimal("1.0"),
            "shares": Decimal("100.0000"),
            "fee": Decimal("0.00"),
            "status": Transaction.Status.CONFIRMED,
        }
        defaults.update(overrides)
        return Transaction.objects.create(**defaults)

    def _price(
        self, asset: Asset, kind: str, price: str, date: dt.date | None = None
    ) -> AssetPrice:
        """创建一条价格记录。"""
        return AssetPrice.objects.create(
            asset=asset,
            kind=kind,
            price=Decimal(price),
            date=date or dt.date(2026, 12, 10),
        )

    def _fx(self, base: str, quote: str, rate: str) -> FxRate:
        """创建一条汇率记录。"""
        return FxRate.objects.create(
            base=base, quote=quote, rate=Decimal(rate), date=dt.date(2026, 12, 10)
        )

    # -- 基础买入 --

    def test_buy_creates_position(self) -> None:
        """单笔买入后，份额、成本、持仓天数正确。"""
        self._tx()
        self._price(self.cn_asset, "nav", "1.2000")

        rows, totals = calculate_positions(self.user)

        self.assertEqual(len(rows), 1)
        r = rows[0]
        self.assertEqual(r.shares, Decimal("100.0000"))
        self.assertEqual(r.remaining_cost, Decimal("1000.00"))
        self.assertEqual(r.cost_per_share, Decimal("10.0000"))
        self.assertEqual(r.market_value, Decimal("120.00"))
        self.assertEqual(r.holding_gain, Decimal("-880.00"))  # 市值 120 - 成本 1000
        self.assertIsNotNone(r.holding_gain_pct)
        self.assertGreater(r.holding_days, 0)

    # -- 卖出（加权平均成本） --

    def test_sell_reduces_by_weighted_average(self) -> None:
        """两次买入不同价位后卖出部分，按加权平均减少成本。"""
        self._tx(trade_date=dt.date(2026, 12, 1), amount=Decimal("1000"), shares=Decimal("100"))
        self._tx(trade_date=dt.date(2026, 12, 2), amount=Decimal("2000"), shares=Decimal("100"))
        # 加权均价 = (1000+2000)/200 = 15
        self._tx(
            type=Transaction.Type.SELL,
            trade_date=dt.date(2026, 12, 3),
            amount=Decimal("1600"),
            shares=Decimal("80"),
            fx_rate=Decimal("1.0"),
        )
        self._price(self.cn_asset, "nav", "16.0000")

        rows, _ = calculate_positions(self.user)

        self.assertEqual(len(rows), 1)
        r = rows[0]
        # 剩余份额: 200 - 80 = 120
        self.assertEqual(r.shares, Decimal("120.0000"))
        # 剩余成本: 3000 * (120/200) = 1800
        self.assertEqual(r.remaining_cost, Decimal("1800.00"))
        # 市值: 120 * 16 = 1920
        self.assertEqual(r.market_value, Decimal("1920.00"))
        self.assertEqual(r.holding_gain, Decimal("120.00"))

    def test_sell_generates_realized_gain(self) -> None:
        """卖出时按加权平均价计算已实现收益。"""
        self._tx(amount=Decimal("1000"), shares=Decimal("100"))  # 成本均价 10
        self._tx(
            type=Transaction.Type.SELL,
            amount=Decimal("1200"),  # 卖出金额
            shares=Decimal("80"),
            fx_rate=Decimal("1.0"),
        )
        self._price(self.cn_asset, "nav", "1.0000")

        rows, _ = calculate_positions(self.user)

        r = rows[0]
        # 卖出成本 = 1000 * 80/100 = 800，已实现收益 = 1200 - 800 = 400
        self.assertEqual(r.realized_gain, Decimal("400.00"))

    def test_full_sell_returns_none(self) -> None:
        """全部卖出后返回 None（不含 include_zero）。"""
        self._tx(amount=Decimal("1000"), shares=Decimal("100"))
        self._tx(
            type=Transaction.Type.SELL,
            amount=Decimal("1200"),
            shares=Decimal("100"),
        )

        rows, totals = calculate_positions(self.user)

        self.assertEqual(len(rows), 0)
        self.assertEqual(totals.count, 0)

    # -- include_zero --

    def test_include_zero_returns_zero_share_row(self) -> None:
        """include_zero=True 时已清仓行保留已实现收益与费用。"""
        self._tx(amount=Decimal("1000"), shares=Decimal("100"), fee=Decimal("2.50"))
        self._tx(
            type=Transaction.Type.SELL,
            amount=Decimal("1200"),
            shares=Decimal("100"),
            fee=Decimal("3.00"),
        )
        self._price(self.cn_asset, "nav", "1.5000")

        rows, _ = calculate_positions(self.user, include_zero=True)

        self.assertEqual(len(rows), 1)
        r = rows[0]
        self.assertEqual(r.shares, Decimal("0.0000"))
        self.assertEqual(r.remaining_cost, Decimal("0.00"))
        self.assertEqual(r.market_value, Decimal("0.00"))
        self.assertEqual(r.holding_gain, Decimal("0.00"))
        self.assertEqual(r.fee_total, Decimal("5.50"))
        self.assertAlmostEqual(r.realized_gain, Decimal("197.00"), places=2)

    # -- 现金分红 --

    def test_cash_dividend_adds_to_realized_gain(self) -> None:
        """现金分红直接计入已实现收益。"""
        self._tx(amount=Decimal("1000"), shares=Decimal("100"))
        self._tx(
            type=Transaction.Type.CASH_DIVIDEND,
            amount=Decimal("50"),
            shares=Decimal("0"),
        )
        self._price(self.cn_asset, "nav", "1.0000")

        rows, _ = calculate_positions(self.user)

        self.assertEqual(rows[0].realized_gain, Decimal("50.00"))

    # -- 转入 / 转出 --

    def test_transfer_in_adds_shares_and_cost(self) -> None:
        """转入增加份额与成本。"""
        self._tx(amount=Decimal("1000"), shares=Decimal("100"))
        self._tx(
            type=Transaction.Type.TRANSFER_IN,
            amount=Decimal("500"),
            shares=Decimal("40"),
        )
        self._price(self.cn_asset, "nav", "10.0000")

        rows, _ = calculate_positions(self.user)

        r = rows[0]
        self.assertEqual(r.shares, Decimal("140.0000"))
        self.assertEqual(r.remaining_cost, Decimal("1500.00"))

    def test_transfer_out_reduces_shares_and_cost_no_gain(self) -> None:
        """转出减少份额与成本，但不产生已实现收益。"""
        self._tx(amount=Decimal("2000"), shares=Decimal("200"))
        self._tx(
            type=Transaction.Type.TRANSFER_OUT,
            amount=Decimal("0"),
            shares=Decimal("-80"),
        )
        self._price(self.cn_asset, "nav", "10.0000")

        rows, _ = calculate_positions(self.user)

        r = rows[0]
        self.assertEqual(r.shares, Decimal("120.0000"))
        self.assertEqual(r.remaining_cost, Decimal("1200.00"))
        self.assertEqual(r.realized_gain, Decimal("0.00"))

    # -- 份额调整 --

    def test_share_adjustment_positive(self) -> None:
        """拆分增加份额，总成本不变。"""
        self._tx(amount=Decimal("1000"), shares=Decimal("100"))
        self._tx(
            type=Transaction.Type.SHARE_ADJUSTMENT,
            amount=Decimal("0"),
            shares=Decimal("20"),
        )
        self._price(self.cn_asset, "nav", "10.0000")

        rows, _ = calculate_positions(self.user)

        r = rows[0]
        self.assertEqual(r.shares, Decimal("120.0000"))
        self.assertEqual(r.remaining_cost, Decimal("1000.00"))
        self.assertEqual(r.cost_per_share, Decimal("8.3333"))

    def test_share_adjustment_negative(self) -> None:
        """合并减少份额，总成本不变。"""
        self._tx(amount=Decimal("1000"), shares=Decimal("100"))
        self._tx(
            type=Transaction.Type.SHARE_ADJUSTMENT,
            amount=Decimal("0"),
            shares=Decimal("-20"),
        )
        self._price(self.cn_asset, "nav", "10.0000")

        rows, _ = calculate_positions(self.user)

        r = rows[0]
        self.assertEqual(r.shares, Decimal("80.0000"))
        self.assertEqual(r.remaining_cost, Decimal("1000.00"))
        self.assertEqual(r.cost_per_share, Decimal("12.5000"))

    # -- 缺价 --

    def test_missing_price_sets_nulls(self) -> None:
        """没有价格记录时，市值和持仓收益为 None。"""
        self._tx()

        rows, _ = calculate_positions(self.user)

        r = rows[0]
        self.assertIsNone(r.market_value)
        self.assertIsNone(r.holding_gain)
        self.assertIsNone(r.holding_gain_pct)
        self.assertIsNone(r.cumulative_gain_pct)

    def test_exchange_venue_uses_close_price(self) -> None:
        """场内交易取收盘价而非净值。"""
        self._tx(venue=self.venue_exchange)
        self._price(self.cn_asset, "close", "15.5000")
        self._price(self.cn_asset, "nav", "14.0000")  # 净值更低，不应被使用

        rows, _ = calculate_positions(self.user)

        self.assertEqual(rows[0].latest_price, Decimal("15.5000"))

    # -- 缺汇率 --

    def test_missing_fx_rate_sets_market_value_none(self) -> None:
        """外币资产无汇率时，市值应为 None。"""
        self._tx(asset=self.us_asset, amount=Decimal("100"), shares=Decimal("10"))
        self._price(self.us_asset, "nav", "50.0000")
        # 不创建 FxRate

        rows, totals = calculate_positions(self.user)

        self.assertIsNone(rows[0].market_value)
        self.assertEqual(totals.missing_fx, 1)

    def test_fx_rate_applied_to_market_value(self) -> None:
        """外币资产有汇率时，市值按汇率折算为 CNY。"""
        self._tx(asset=self.us_asset, amount=Decimal("100"), shares=Decimal("10"))
        self._price(self.us_asset, "nav", "50.0000")
        self._fx("USD", "CNY", "7.2000")

        rows, _ = calculate_positions(self.user)

        # 市值 = 10 * 50 * 7.2 = 3600
        self.assertEqual(rows[0].market_value, Decimal("3600.00"))

    # -- 累计收益率 --

    def test_cumulative_gain_pct_with_holding_gain_only(self) -> None:
        """纯持仓收益场景：无卖出、无分红。"""
        self._tx(amount=Decimal("1000"), shares=Decimal("100"))
        self._price(self.cn_asset, "nav", "12.0000")

        rows, _ = calculate_positions(self.user)

        r = rows[0]
        # holding_gain = 1200 - 1000 = 200, realized=0, cost_of_sold=0
        # cumulative = (200 + 0 - 0) / (1000 + 0) * 100 = 20%
        cumulative = r.cumulative_gain_pct
        assert cumulative is not None
        self.assertAlmostEqual(cumulative, Decimal("20.00"), places=2)

    def test_cumulative_gain_pct_with_sell(self) -> None:
        """卖出后累计收益率合并已实现与未实现收益。"""
        self._tx(amount=Decimal("1000"), shares=Decimal("100"))
        self._tx(
            type=Transaction.Type.SELL,
            amount=Decimal("600"),
            shares=Decimal("50"),
        )
        self._price(self.cn_asset, "nav", "11.0000")

        rows, _ = calculate_positions(self.user)

        r = rows[0]
        # 剩余: 50 股, cost=500, mv=550, holding_gain=50
        # realized_gain = 600 - 500 = 100
        # cumulative = (50 + 100) / (500 + 500) * 100 = 15%
        cumulative = r.cumulative_gain_pct
        assert cumulative is not None
        self.assertAlmostEqual(cumulative, Decimal("15.00"), places=2)

    def test_cumulative_gain_pct_includes_dividend(self) -> None:
        """分红计入累计收益率分子。"""
        self._tx(amount=Decimal("1000"), shares=Decimal("100"))
        self._tx(
            type=Transaction.Type.CASH_DIVIDEND,
            amount=Decimal("50"),
            shares=Decimal("0"),
        )
        self._price(self.cn_asset, "nav", "10.0000")

        rows, _ = calculate_positions(self.user)

        r = rows[0]
        # holding_gain = 1000 - 1000 = 0, realized=50
        # cumulative = (0 + 50) / 1000 * 100 = 5%
        cumulative = r.cumulative_gain_pct
        assert cumulative is not None
        self.assertAlmostEqual(cumulative, Decimal("5.00"), places=2)

    def test_cumulative_gain_pct_zero_share_row(self) -> None:
        """已清仓行的累计收益率基于已实现收益与已卖出成本。"""
        self._tx(amount=Decimal("1000"), shares=Decimal("100"))
        self._tx(
            type=Transaction.Type.SELL,
            amount=Decimal("1200"),
            shares=Decimal("100"),
        )
        self._price(self.cn_asset, "nav", "1.0000")

        rows, _ = calculate_positions(self.user, include_zero=True)

        r = rows[0]
        # 已实现 = 1200 - 1000 = 200, cost_of_sold = 1000, holding=0
        # cumulative = (0 + 200) / (0 + 1000) * 100 = 20%
        cumulative = r.cumulative_gain_pct
        assert cumulative is not None
        self.assertAlmostEqual(cumulative, Decimal("20.00"), places=2)

    # -- 初始持仓的已实现收益扣除 --

    def test_opening_balance_realized_gain_deducted(self) -> None:
        """opening_balance 携带的历史已实现收益应从累计收益率分子扣除。"""
        self._tx(
            type=Transaction.Type.OPENING_BALANCE,
            amount=Decimal("1000"),
            shares=Decimal("100"),
            realized_gain=Decimal("200"),  # 历史已实现
        )
        self._tx(
            type=Transaction.Type.CASH_DIVIDEND,
            amount=Decimal("50"),
            shares=Decimal("0"),
        )
        self._price(self.cn_asset, "nav", "10.0000")

        rows, _ = calculate_positions(self.user)

        r = rows[0]
        self.assertEqual(r.realized_gain, Decimal("250.00"))
        self.assertEqual(r.cumulative_gain_pct, Decimal("5.00"))

    # -- 多 bucket --

    def test_multiple_buckets_by_venue(self) -> None:
        """同一资产不同场所分成不同持仓行。"""
        self._tx(venue=self.venue_otc, amount=Decimal("500"), shares=Decimal("50"))
        self._tx(venue=self.venue_exchange, amount=Decimal("500"), shares=Decimal("50"))
        self._price(self.cn_asset, "nav", "10.0000")
        self._price(self.cn_asset, "close", "10.0000")

        rows, _ = calculate_positions(self.user)

        self.assertEqual(len(rows), 2)

    # -- 费用 --

    def test_fee_accumulated_across_transactions(self) -> None:
        """费用在交易中累加。"""
        self._tx(fee=Decimal("2.00"))
        self._tx(fee=Decimal("3.50"))
        self._price(self.cn_asset, "nav", "1.0000")

        rows, _ = calculate_positions(self.user)

        self.assertEqual(rows[0].fee_total, Decimal("5.50"))

    # -- 权重 --

    def test_weight_sum_is_100(self) -> None:
        """两条持仓的权重之和应为 100。"""
        asset2 = Asset.objects.create(
            code="000002", name="基金二", type="bond", currency="CNY", market="CN"
        )
        self._tx(amount=Decimal("600"), shares=Decimal("60"))
        self._tx(asset=asset2, amount=Decimal("400"), shares=Decimal("40"))
        self._price(self.cn_asset, "nav", "10.0000")
        self._price(asset2, "nav", "10.0000")

        rows, _ = calculate_positions(self.user)

        self.assertAlmostEqual(rows[0].weight or Decimal("0"), Decimal("60.00"), places=2)
        self.assertAlmostEqual(rows[1].weight or Decimal("0"), Decimal("40.00"), places=2)

    # -- totals --

    def test_totals_aggregate_all_rows(self) -> None:
        """全量合计汇总所有行的市值、成本与收益。"""
        asset2 = Asset.objects.create(
            code="000003", name="基金三", type="index", currency="CNY", market="CN"
        )
        self._tx(amount=Decimal("600"), shares=Decimal("60"))
        self._tx(asset=asset2, amount=Decimal("400"), shares=Decimal("40"))
        self._price(self.cn_asset, "nav", "11.0000")
        self._price(asset2, "nav", "9.0000")

        rows, totals = calculate_positions(self.user)

        self.assertEqual(totals.count, 2)
        self.assertEqual(totals.market_value, Decimal("660.00") + Decimal("360.00"))
        self.assertEqual(totals.remaining_cost, Decimal("600.00") + Decimal("400.00"))

    # -- 空用户 / as-of / 已实现收益不重复 --

    def test_empty_user_returns_zero_totals(self) -> None:
        """没有任何已确认交易时返回空列表与全零合计（不能抛 TypeError）。"""
        empty = User.objects.create_user(
            "empty-one", email="empty@example.com", password="pw-123456"
        )

        rows, totals = calculate_positions(empty)

        self.assertEqual(rows, [])
        self.assertEqual(totals.count, 0)
        self.assertEqual(totals.market_value, Decimal("0.00"))
        self.assertEqual(totals.realized_gain, Decimal("0.00"))
        self.assertEqual(totals.missing_price, 0)

    def test_as_of_excludes_later_trades_and_prices(self) -> None:
        """as-of 语义：结算日之后的交易与价格不参与计算。"""
        self._tx(trade_date=dt.date(2026, 12, 5))
        self._tx(
            trade_date=dt.date(2026, 12, 20),
            amount=Decimal("500"),
            shares=Decimal("50"),
        )
        self._price(self.cn_asset, "nav", "10.0000", date=dt.date(2026, 12, 8))
        self._price(self.cn_asset, "nav", "20.0000", date=dt.date(2026, 12, 21))

        rows, totals = calculate_positions(self.user, dt.date(2026, 12, 10))

        self.assertEqual(len(rows), 1)
        # 只看到 12-05 的 100 份 × 12-08 的 10 元
        self.assertEqual(totals.market_value, Decimal("1000.00"))

    def test_realized_gain_not_double_counted_across_channels(self) -> None:
        """跨渠道归集不能让 totals.realized_gain 重复计算同一笔收益。"""
        channel2 = Channel.objects.create(user=self.user, name="天天基金", type="third_party")
        # 渠道 A：买入后全部卖出，产生 100 已实现收益
        self._tx(amount=Decimal("1000"), shares=Decimal("100"))
        self._tx(
            type=Transaction.Type.SELL,
            trade_date=dt.date(2026, 12, 2),
            amount=Decimal("1100"),
            shares=Decimal("100"),
        )
        # 渠道 B：同资产仍有持仓
        self._tx(
            channel=channel2,
            trade_date=dt.date(2026, 12, 3),
            amount=Decimal("500"),
            shares=Decimal("50"),
        )
        self._price(self.cn_asset, "nav", "10.0000")

        _, totals_live = calculate_positions(self.user, include_zero=False)
        _, totals_all = calculate_positions(self.user, include_zero=True)

        # 两种模式看到的已实现收益必须一致，且等于真实值 100
        self.assertEqual(totals_live.realized_gain, Decimal("100.00"))
        self.assertEqual(totals_all.realized_gain, Decimal("100.00"))


class SettleSnapshotTests(TestCase):
    """``settle_snapshot`` 命令：快照落库、幂等与当日涨跌口径。"""

    user: User
    asset: Asset
    channel: Channel
    settle_date: dt.date

    @classmethod
    def setUpTestData(cls) -> None:
        """创建共享的用户、资产与渠道。"""
        cls.user = User.objects.create_user(
            "settler", email="settler@example.com", password="pw-123456"
        )
        cls.asset = Asset.objects.create(
            code="110020", name="结算基金", type="mix", currency="CNY", market="CN"
        )
        cls.channel = Channel.objects.create(
            user=cls.user, name="招商银行", type="bank", is_default=True
        )
        cls.settle_date = dt.date(2026, 12, 10)

    def _buy(self, *, day: dt.date, amount: str, shares: str, **kw: Any) -> Transaction:
        return Transaction.objects.create(
            user=self.user,
            asset=self.asset,
            channel=self.channel,
            venue=Transaction.Venue.OTC,
            type=kw.pop("type", Transaction.Type.BUY),
            trade_date=day,
            amount=Decimal(amount),
            fx_rate=Decimal("1.0"),
            shares=Decimal(shares),
            fee=Decimal("0.00"),
            status=kw.pop("status", Transaction.Status.CONFIRMED),
            **kw,
        )

    def _price(self, price: str, day: dt.date) -> None:
        AssetPrice.objects.create(asset=self.asset, kind="nav", price=Decimal(price), date=day)

    def _settle(self, day: dt.date, *, force: bool = False) -> bool:
        return Command()._settle_user(self.user, day, force=force)

    def test_writes_snapshot_for_first_day(self) -> None:
        """无前序快照时照常落库，涨跌置空并写入原因。"""
        self._buy(day=dt.date(2026, 12, 9), amount="1000", shares="100")
        self._price("10.0000", dt.date(2026, 12, 9))

        Command()._settle_user(self.user, self.settle_date, force=False)

        snap = DailySnapshot.objects.get(user=self.user, date=self.settle_date)
        self.assertEqual(snap.total_market_value, Decimal("1000.00"))
        self.assertIsNone(snap.daily_gain)
        self.assertEqual(snap.daily_gain_reason, "缺少前一日快照")

    def test_daily_gain_uses_previous_snapshot(self) -> None:
        """有完整前序快照时算出当日涨跌，并扣掉当日净流入。"""
        self._buy(day=dt.date(2026, 12, 9), amount="1000", shares="100")
        self._price("10.0000", dt.date(2026, 12, 9))
        Command()._settle_user(self.user, dt.date(2026, 12, 9), force=False)

        # 次日价格涨到 11，无新买入
        self._price("11.0000", self.settle_date)
        Command()._settle_user(self.user, self.settle_date, force=False)

        snap = DailySnapshot.objects.get(user=self.user, date=self.settle_date)
        self.assertEqual(snap.total_market_value, Decimal("1100.00"))
        self.assertEqual(snap.daily_gain, Decimal("100.00"))
        self.assertIsNotNone(snap.daily_gain_pct)

    def test_purchase_does_not_look_like_gain(self) -> None:
        """当日买入的金额从涨跌里扣除，不能被当成收益。"""
        self._buy(day=dt.date(2026, 12, 9), amount="1000", shares="100")
        self._price("10.0000", dt.date(2026, 12, 9))
        Command()._settle_user(self.user, dt.date(2026, 12, 9), force=False)

        # 当日再买 500，价格不变
        self._buy(day=self.settle_date, amount="500", shares="50")
        self._price("10.0000", self.settle_date)
        Command()._settle_user(self.user, self.settle_date, force=False)

        snap = DailySnapshot.objects.get(user=self.user, date=self.settle_date)
        self.assertEqual(snap.net_inflow, Decimal("500.00"))
        self.assertEqual(snap.daily_gain, Decimal("0.00"))

    def test_skips_existing_snapshot_without_force(self) -> None:
        """重复执行不产生新行，也不改写已有值。"""
        self._buy(day=dt.date(2026, 12, 9), amount="1000", shares="100")
        self._price("10.0000", dt.date(2026, 12, 9))
        Command()._settle_user(self.user, self.settle_date, force=False)

        before = DailySnapshot.objects.get(user=self.user, date=self.settle_date)
        Command()._settle_user(self.user, self.settle_date, force=False)

        rows = DailySnapshot.objects.filter(user=self.user, date=self.settle_date)
        self.assertEqual(rows.count(), 1)
        self.assertEqual(rows.first().total_market_value, before.total_market_value)  # type: ignore[union-attr]

    def test_force_updates_in_place(self) -> None:
        """--force 就地更新，不新增行。"""
        self._buy(day=dt.date(2026, 12, 9), amount="1000", shares="100")
        self._price("10.0000", dt.date(2026, 12, 9))
        Command()._settle_user(self.user, self.settle_date, force=False)

        self._price("12.0000", self.settle_date)
        Command()._settle_user(self.user, self.settle_date, force=True)

        rows = DailySnapshot.objects.filter(user=self.user, date=self.settle_date)
        self.assertEqual(rows.count(), 1)
        self.assertEqual(rows.first().total_market_value, Decimal("1200.00"))  # type: ignore[union-attr]

    def test_missing_price_blocks_daily_gain(self) -> None:
        """当日缺价格时照常写快照，但涨跌置空并说明原因。"""
        self._buy(day=dt.date(2026, 12, 9), amount="1000", shares="100")
        # 故意不给价格
        Command()._settle_user(self.user, self.settle_date, force=False)

        snap = DailySnapshot.objects.get(user=self.user, date=self.settle_date)
        self.assertIsNone(snap.daily_gain)
        self.assertEqual(snap.missing_price, 1)
        self.assertEqual(snap.daily_gain_reason, "当日缺价格，涨跌无法计算")

    def test_incomplete_previous_snapshot_not_used_as_baseline(self) -> None:
        """前一日快照本身缺数据时，不能拿它做基准算涨跌。"""
        self._buy(day=dt.date(2026, 12, 8), amount="1000", shares="100")
        self._price("10.0000", dt.date(2026, 12, 9))
        DailySnapshot.objects.create(
            user=self.user,
            date=dt.date(2026, 12, 9),
            total_market_value=Decimal("0.00"),
            remaining_cost=Decimal("0.00"),
            holding_gain=Decimal("0.00"),
            realized_gain=Decimal("0.00"),
            in_transit=Decimal("0.00"),
            net_inflow=Decimal("0.00"),
            missing_price=1,
            missing_fx=0,
            daily_gain_reason="当日缺价格，涨跌无法计算",
        )

        Command()._settle_user(self.user, self.settle_date, force=False)

        snap = DailySnapshot.objects.get(user=self.user, date=self.settle_date)
        self.assertIsNone(snap.daily_gain)
        self.assertEqual(snap.daily_gain_reason, "前一日快照缺数据")

    def test_sell_without_confirm_date_enters_net_inflow(self) -> None:
        """confirm_date 为空的卖出按成交日归属，资金回笼不能漏算。"""
        self._buy(day=dt.date(2026, 12, 9), amount="1000", shares="100")
        self._price("10.0000", dt.date(2026, 12, 9))
        Command()._settle_user(self.user, dt.date(2026, 12, 9), force=False)

        self._buy(
            day=self.settle_date,
            amount="600",
            shares="50",
            type=Transaction.Type.SELL,
            confirm_date=None,
        )
        Command()._settle_user(self.user, self.settle_date, force=False)

        snap = DailySnapshot.objects.get(user=self.user, date=self.settle_date)
        self.assertEqual(snap.net_inflow, Decimal("-600.00"))
