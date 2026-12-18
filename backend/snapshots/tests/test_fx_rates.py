"""手工汇率修订、删除和依赖快照回补。"""

from datetime import date, timedelta
from unittest.mock import patch

from django.contrib.auth.models import User
from django.db import DataError
from django.test import TestCase
from django.urls import reverse

from channels.models import UserChannel
from core.tests.clients import open_page
from market_data.models import Asset, AssetPrice, FxRate
from market_data.services.quotes import store_quotes
from snapshots.models import DailySnapshot
from snapshots.returns import REASON_OPENING
from snapshots.settlement import settle_day
from transactions.models import Transaction


class FxRateSettlementTests(TestCase):
    """验证修订和删除时的即时回补，已完整的估值另由后台任务重算。"""

    friday = date(2026, 11, 20)
    monday = date(2026, 11, 23)
    tuesday = date(2026, 11, 24)

    def setUp(self) -> None:
        """结算时保留一笔使用成交汇率 6 的美元持仓。"""
        open_page(self.client, User.objects.create_user("editor", email="editor@example.test"))
        self.url = reverse("market_data:fx-rate-list")
        self.asset = Asset.objects.create(code="US", type="index", currency="USD")
        self.order = self.holding("first", 100)
        AssetPrice.objects.create(asset=self.asset, kind="nav", date=self.friday, price=10)
        AssetPrice.objects.create(asset=self.asset, kind="nav", date=self.tuesday, price=12)

    def holding(self, name: str, units: int) -> Transaction:
        """不同账本的相同资产使用共享估值汇率。"""
        user = User.objects.create_user(name, email=f"{name}@example.test")
        return Transaction.objects.create(
            user=user,
            asset=self.asset,
            channel=UserChannel.objects.create(user=user, name="银行", type="bank"),
            type="buy",
            trade_date=self.friday,
            confirm_date=self.friday,
            confirmed_amount=10 * units,
            status="confirmed",
            venue="otc",
            fx_rate=6,
            amount=10 * units,
            shares=units,
        )

    def snap(self, day: date) -> DailySnapshot:
        """重读首个账本的已存快照。"""
        return DailySnapshot.objects.get(user=self.order.user, date=day)

    def put(self, day: date, rate: int, expected: int = 200) -> None:
        """通过手工接口调整估值汇率。"""
        data = {"base": "USD", "quote": "CNY", "date": str(day), "rate": rate}
        response = self.client.post(self.url, data, content_type="application/json")
        self.assertEqual(response.status_code, expected)

    def delete(self, day: date, expected: int = 204) -> None:
        """按日期删除手工值。"""
        url = f"{self.url}?base=USD&quote=CNY&date={day}"
        self.assertEqual(self.client.delete(url).status_code, expected)

    def test_shared_carry_over_revisions_and_rollback(self) -> None:
        """复用冻结份额，回退早先汇率或恢复缺数，失败时回滚整个行情写入。"""
        peer = self.holding("peer", 10)
        self.put(self.tuesday, 8)
        for user in (self.order.user, peer.user):
            for day in (self.friday, self.monday, self.tuesday):
                settle_day(user, day)
        self.assertEqual(self.snap(self.monday).missing_fx, 1)
        Transaction.objects.filter(pk=self.order.pk).update(shares=500)
        self.put(self.friday, 7)
        self.assertEqual(self.snap(self.friday).total_market_value, 7000)
        self.assertEqual(self.snap(self.monday).total_market_value, 7000)
        self.assertEqual(self.snap(self.monday).remaining_cost, 6000)
        self.assertEqual(self.snap(self.tuesday).daily_gain, 2600)
        self.put(self.friday, 9)
        self.assertEqual(self.snap(self.friday).total_market_value, 7000)
        self.assertEqual(self.snap(self.monday).total_market_value, 9000)
        self.assertEqual(self.snap(self.tuesday).daily_gain, 600)
        other = DailySnapshot.objects.get(user=peer.user, date=self.monday)
        self.assertEqual(other.total_market_value, 900)
        with patch("snapshots.repairs.refresh_return", side_effect=DataError):
            self.put(self.friday, 10, 400)
            self.delete(self.friday, 400)
        self.assertEqual(FxRate.objects.get(date=self.friday).rate, 9)
        self.assertEqual(self.snap(self.monday).total_market_value, 9000)
        self.put(self.friday - timedelta(days=1), 5)
        self.assertEqual(self.snap(self.monday).total_market_value, 9000)
        self.delete(self.friday)
        self.assertEqual(self.snap(self.monday).total_market_value, 5000)
        self.delete(self.friday - timedelta(days=1))
        self.assertEqual(self.snap(self.monday).missing_fx, 1)
        self.assertIsNone(self.snap(self.tuesday).daily_gain)
        self.order.refresh_from_db()
        self.assertEqual(self.order.fx_rate, 6)

    def test_weekend_closes_on_friday_reference_rate(self) -> None:
        """周六的美元估值等待周五的汇率，周五补齐后无须再等周末报价。"""
        saturday = self.friday + timedelta(days=1)
        settle_day(self.order.user, saturday)
        self.assertTrue(self.snap(saturday).fx_dependencies.exists())
        self.put(self.friday, 7)
        snap = self.snap(saturday)
        self.assertEqual((snap.total_market_value, snap.missing_fx), (7000, 0))
        self.assertFalse(snap.fx_dependencies.exists())
        self.assertEqual(snap.valuation_inputs, [])
        settle_day(self.order.user, saturday, force=True)
        self.assertEqual(self.snap(saturday).valuation_inputs, [])

    def test_price_gap_retains_exact_rate_dependency(self) -> None:
        """即使估值日有同日汇率，缺少价格时也允许修订汇率。"""
        self.put(self.monday, 7)
        settle_day(self.order.user, self.monday)
        self.assertFalse(self.snap(self.monday).fx_dependencies.exists())
        self.put(self.monday, 8)
        self.assertEqual(self.snap(self.monday).total_market_value, 8000)
        self.delete(self.monday)
        self.assertEqual(self.snap(self.monday).missing_fx, 1)
        store_quotes(rates=[FxRate(base="USD", quote="CNY", date=self.monday, rate=7)])
        self.assertEqual(self.snap(self.monday).total_market_value, 7000)

    def test_intervening_opening_uses_its_own_day(self) -> None:
        """跳过建仓日结算时，回补修改收益中的建仓估值，不改后续完整市值。"""
        Transaction.objects.filter(pk=self.order.pk).update(
            type="opening_balance", trade_date=self.monday, confirm_date=None, confirmed_amount=None
        )
        self.put(self.tuesday, 8)
        self.put(self.friday, 7)
        settle_day(self.order.user, self.friday)
        settle_day(self.order.user, self.tuesday)
        self.assertEqual(self.snap(self.tuesday).daily_gain, 2600)
        self.put(self.friday, 8)
        self.assertEqual(self.snap(self.tuesday).daily_gain, 1600)
        self.delete(self.friday)
        self.assertEqual(self.snap(self.tuesday).daily_gain_reason, REASON_OPENING)
        self.put(self.monday, 9)
        self.assertEqual(self.snap(self.tuesday).daily_gain, 600)
        self.assertEqual(self.snap(self.tuesday).total_market_value, 9600)
