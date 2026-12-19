"""收益分析按账本隔离，保留试算、历史缺口、转移与正式日结的边界。"""

from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Any
from unittest.mock import patch

from django.contrib.auth.models import User
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone
from rest_framework import serializers

from analytics.serializers import GainPointSerializer
from analytics.services import GainPoint, performance
from channels.models import UserChannel
from core.tests.clients import open_page
from market_data.calendar import SHANGHAI
from market_data.models import Asset, AssetPrice
from market_data.services.quotes import store_quotes
from snapshots.models import DailySnapshot
from snapshots.settlement import settle_day
from transactions.models import Transaction


class PerformanceTests(TestCase):
    """快照不足时不以零补齐，只有日期连续的日收益参与月度汇总。"""

    today = date(2026, 12, 2)

    def setUp(self) -> None:
        """两个账号使用同一分析入口。"""
        self.owner = User.objects.create_user("analyst", email="analyst@example.test")
        self.other = User.objects.create_user("other", email="other@example.test")
        open_page(self.client, self.owner)
        self.url = reverse("analytics:performance")
        self.enterContext(
            patch(
                "django.utils.timezone.now",
                return_value=datetime(2026, 12, 2, 23, 55, tzinfo=SHANGHAI),
            )
        )

    def close(self, day: date, **changes: Any) -> DailySnapshot:
        """默认每个日结均有 50.01 元持仓收益及 1.02 元已实现收益。"""
        return DailySnapshot.objects.create(
            **{
                "user": self.owner,
                "date": day,
                "total_market_value": Decimal("150.01"),
                "remaining_cost": 100,
                "holding_gain": Decimal("50.01"),
                "realized_gain": Decimal("1.02"),
                "in_transit": 0,
                "net_inflow": 0,
                "daily_gain": Decimal("0.01"),
                **changes,
            }
        )

    @timezone.override("Pacific/Kiritimati")
    def test_scope_and_read_only(self) -> None:
        """上海未跨日时不取明天的数据。身份、方法与范围校验均不写入。"""
        self.assertEqual(self.url, "/api/analytics/performance/")
        self.close(self.today, user=self.other)
        self.close(self.today, pending_close=True)
        self.close(self.today + timedelta(days=1))
        response = self.client.get(self.url, {"user": self.other.pk})
        self.assertEqual(response.json(), {"points": [], "months": []})
        self.assertIn("no-store", response.headers["Cache-Control"])
        self.assertEqual(self.client.get(self.url, {"range": "week"}).status_code, 400)
        self.assertEqual(self.client.post(self.url).status_code, 405)
        blocked = self.client.get(self.url, HTTP_X_USER_ID=str(self.other.pk))
        self.assertEqual(blocked.status_code, 403)
        self.client.logout()
        self.assertEqual(self.client.get(self.url).status_code, 403)
        self.assertEqual(DailySnapshot.objects.count(), 3)

    def test_point_fields_match_serializer_contract(self) -> None:
        """逐点快速输出仍与声明的日期、金额、缺口及估算标记格式一致。"""
        serializer = GainPointSerializer()
        for point in (
            GainPoint(self.today, None, None, Decimal("-0.01"), 2, 1, False),
            GainPoint(self.today, Decimal(0), Decimal("-1.20"), Decimal("1.20"), 0, 0, True),
            GainPoint(
                self.today,
                Decimal("1999999999999999999.98"),
                Decimal("999999999999999999.99"),
                Decimal("999999999999999999.99"),
                0,
                0,
                False,
            ),
        ):
            with self.subTest(point=point):
                expected = serializers.Serializer.to_representation(serializer, point)
                self.assertEqual(serializer.to_representation(point), expected)

    def test_period_boundary_and_cents(self) -> None:
        """取区间外的前一天作基准，不展示基准，不把历史已实现收益重复计入。"""
        start = self.today - timedelta(days=29)
        self.close(start - timedelta(days=1))
        for delta in range(30):
            self.close(start + timedelta(days=delta))
        with self.assertNumQueries(1):
            report = performance(self.owner, "month", today=self.today)
        self.assertEqual(len(report.points), 30)
        body = self.client.get(self.url, {"range": "month"}).json()
        self.assertEqual(body["points"][0]["date"], str(start))
        self.assertEqual(body["points"][-1]["total_gain"], "51.03")
        self.assertEqual(
            body["months"],
            [
                {
                    "start": "2026-12-01",
                    "end": "2026-12-02",
                    "gain": "0.02",
                    "unavailable_days": 0,
                    "estimated": False,
                },
                {
                    "start": "2026-11-03",
                    "end": "2026-11-30",
                    "gain": "0.28",
                    "unavailable_days": 0,
                    "estimated": False,
                },
            ],
        )
        self.assertEqual(len(self.client.get(self.url).json()["points"]), 31)

    def test_gap_missing_fx_and_transfer(self) -> None:
        """跨月缺日、转移与缺汇率不能被累计成当月的零收益。"""
        self.close(date(2026, 11, 28), daily_gain=None)
        self.close(date(2026, 11, 29), daily_gain=None, daily_gain_reason="转移")
        self.close(date(2026, 12, 1), daily_gain=500)
        self.close(self.today, missing_fx=1, daily_gain=None)
        body = self.client.get(self.url).json()
        self.assertEqual([r["gain"] for r in body["months"]], [None, None])
        self.assertEqual([r["unavailable_days"] for r in body["months"]], [2, 3])
        self.assertEqual(body["points"][-1]["realized_gain"], "1.02")
        self.assertIsNone(body["points"][-1]["total_gain"])
        self.assertIsNone(body["points"][-1]["holding_gain"])
        self.assertEqual(body["points"][1]["total_gain"], "51.03")

    def test_quote_repair_updates_history_and_clear_removes_it(self) -> None:
        """缺价、暂估、补价、完整月内收益和清空账本通过真实服务串联。"""
        fund = Asset.objects.create(code="NAV", type="index")
        start = date(2026, 11, 27)
        Transaction.objects.create(
            user=self.owner,
            asset=fund,
            channel=UserChannel.objects.create(user=self.owner, name="银行"),
            type="buy",
            venue="otc",
            trade_date=start,
            confirm_date=start,
            confirmed_amount=100,
            amount=100,
            shares=10,
            status="confirmed",
        )
        store_quotes(prices=[AssetPrice(asset=fund, kind="nav", date=start, price=10)])
        for delta in range(6):
            settle_day(self.owner, start + timedelta(days=delta))
        initial = self.client.get(self.url).json()
        self.assertTrue(initial["points"][-2]["estimated"])
        self.assertIsNone(initial["points"][-1]["total_gain"])
        self.assertIsNone(initial["months"][0]["gain"])
        store_quotes(
            prices=[
                AssetPrice(asset=fund, kind="nav", date=start + timedelta(days=i), price=7 + i)
                for i in range(3, 6)
            ]
        )
        updated = self.client.get(self.url).json()
        summary = self.client.get(reverse("portfolio:summary")).json()
        self.assertEqual(updated["points"][-1]["total_gain"], summary["total_gain"])
        self.assertEqual(updated["months"][0]["gain"], "20.00")
        self.assertFalse(updated["months"][0]["estimated"])
        self.assertFalse(updated["points"][-1]["estimated"])
        result = self.client.post(
            reverse("data_management:clear"),
            {"user_id": self.owner.pk, "confirm_text": "确认删除"},
            content_type="application/json",
        )
        self.assertEqual(result.json()["snapshots"], 6)
        self.assertEqual(self.client.get(self.url).json(), {"points": [], "months": []})
        self.assertEqual(fund.prices.count(), 4)
