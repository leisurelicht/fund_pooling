"""手工汇率的共享、自动同步优先级与依赖快照回补。"""

from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from unittest.mock import patch
from urllib.parse import urlencode

from django.contrib.auth.models import User
from django.db import DataError
from django.test import TestCase
from django.urls import reverse

from channels.models import UserChannel
from portfolio.domain.snapshots import REASON_OPENING, settle_day, store_quotes
from portfolio.models import Asset, AssetPrice, DailySnapshot, FxRate, Transaction
from portfolio.quotes import sources


class FxRateTests(TestCase):
    """汇率写入只改变共享行情，不修改账本的同步时间或成交汇率。"""

    day = date(2026, 11, 20)
    key = {"base": "USD", "quote": "CNY", "date": str(day)}

    def setUp(self) -> None:
        """从无设置的空账本开始。"""
        self.client.force_login(User.objects.create_user("editor", email="editor@example.test"))
        self.url = reverse("portfolio:fx-rate-list")
        self.target = f"{self.url}?{urlencode(self.key)}"

    def test_manual_priority_until_deleted(self) -> None:
        """手工填写、同日覆盖与删除都不推进成功时间，删除后才恢复自动同步。"""
        settings = reverse("portfolio:settings")
        sync = reverse("portfolio:asset-sync")
        initial = self.client.get(settings).json()
        self.assertIsNone(initial["fx_synced_at"])
        response = self.client.post(
            self.url, self.key | {"rate": "7.2500"}, content_type="application/json"
        )
        self.assertEqual(response.status_code, 200)
        expected = self.key | {"rate": "7.250000", "source": "manual"}
        self.assertEqual(response.json(), expected)
        self.assertEqual(self.client.get(settings).json(), initial)
        now = datetime(2026, 11, 21, 10, tzinfo=sources.SHANGHAI)
        with (
            patch("portfolio.quotes.sync.timezone.now", return_value=now),
            patch.object(sources, "usd_cny_rates", return_value={self.day: Decimal("6.75")}) as fx,
        ):
            self.assertEqual(self.client.post(sync).json()["fx"], {"success": 0, "failed": 0})
            fx.assert_not_called()
            self.assertEqual(self.client.get(self.url).json()["results"], [expected])
            self.assertEqual(self.client.delete(self.target).status_code, 204)
            self.assertEqual(self.client.delete(self.target).status_code, 404)
            self.assertEqual(self.client.get(settings).json(), initial)
            self.assertEqual(self.client.post(sync).json()["fx"], {"success": 1, "failed": 0})
            fx.assert_called_once_with({self.day})
        saved = self.client.get(settings).json()
        self.assertEqual(saved["fx_synced_at"], now.isoformat())
        row = FxRate.objects.get()
        self.assertEqual((row.source, row.provider), ("auto", sources.FX_PROVIDER))
        self.assertEqual(self.client.delete(self.target).status_code, 409)
        for value in ("6.750000", "0.000001", "999999999999.999999"):
            body = self.key | {"rate": value, "source": "auto", "provider": "fake"}
            self.assertEqual(
                self.client.post(self.url, body, content_type="application/json").json(),
                expected | {"rate": value},
            )
            row.refresh_from_db()
            self.assertEqual((row.rate, row.source, row.provider), (Decimal(value), "manual", ""))
            # 已在途中、迟于手工请求落库的自动行情也不能覆盖。
            auto = FxRate(base="USD", quote="CNY", date=self.day, rate=8)
            self.assertEqual(store_quotes(rates=[auto]), 0)
            self.assertEqual(FxRate.objects.get().rate, Decimal(value))
        self.assertEqual(self.client.get(settings).json(), saved)

    def test_shared_pagination_and_pair_selection(self) -> None:
        """同日多币种排序确定，整页数和上限与账本列表一致。"""
        self.assertEqual(self.url, "/api/portfolio/fx-rates/")
        FxRate.objects.bulk_create(
            FxRate(base="USD", quote="CNY", date=self.day - timedelta(days=i), rate=7)
            for i in range(101)
        )
        euro = self.key | {"base": "EUR", "rate": "8.123456"}
        self.assertEqual(
            self.client.post(self.url, euro, content_type="application/json").status_code, 200
        )
        self.client.force_login(User.objects.create_user("peer", email="peer@example.test"))
        listing = self.client.get(self.url).json()
        self.assertEqual((listing["count"], len(listing["results"])), (102, 20))
        self.assertEqual(listing["results"][0], euro | {"source": "manual"})
        self.assertEqual(listing["results"][1], self.key | {"source": "auto", "rate": "7.000000"})
        pair = {"base": "USD", "quote": "CNY", "page_size": "101"}
        first = self.client.get(self.url, pair).json()
        self.assertEqual((first["count"], len(first["results"])), (101, 100))
        second = self.client.get(self.url, pair | {"page": "2"}).json()
        self.assertEqual(len(second["results"]), 1)
        self.assertEqual(second["results"][0]["date"], str(self.day - timedelta(days=100)))
        self.assertEqual(self.client.delete(f"{self.url}?{urlencode(euro)}").status_code, 204)
        self.assertEqual(FxRate.objects.count(), 101)

    def test_invalid_keys_dates_rates_and_access(self) -> None:
        """拒绝倒置或残缺的币种对、非法日期、精度错误和未登录请求。"""
        for pair in (
            {"base": "USD"},
            {"quote": "CNY"},
            {"base": "CNY", "quote": "USD"},
            {"base": "CNY", "quote": "CNY"},
            {"base": "usd", "quote": "CNY"},
            {"base": "US1", "quote": "CNY"},
            {"base": "USD", "quote": ""},
        ):
            self.assertEqual(self.client.get(self.url, pair).status_code, 400)
            self.assert_invalid_key(pair | {"date": str(self.day)})
        self.assert_invalid_key({"base": "USD", "quote": "CNY"})
        for day in ("20261120", "2026-02-29", "2026-1-1", ""):
            self.assert_invalid_key(self.key | {"date": day})
        for rate in ("", "0", "-1", "7.1234567", "1000000000000", "NaN", "Infinity", None, True):
            response = self.client.post(
                self.url, self.key | {"rate": rate}, content_type="application/json"
            )
            self.assertEqual(response.status_code, 400)
        self.client.logout()
        self.assertEqual(self.client.get(self.url).status_code, 403)
        self.assertEqual(self.client.post(self.url, self.key | {"rate": "7"}).status_code, 403)
        self.assertEqual(self.client.delete(self.target).status_code, 403)
        self.assertFalse(FxRate.objects.exists())

    def assert_invalid_key(self, key: dict[str, str]) -> None:
        """校验写入和删除使用相同键。"""
        response = self.client.post(self.url, key | {"rate": "7"}, content_type="application/json")
        self.assertEqual(response.status_code, 400)
        self.assertEqual(self.client.delete(f"{self.url}?{urlencode(key)}").status_code, 400)

    def test_shanghai_midnight(self) -> None:
        """仅允许写入上海当日或以前的汇率。"""
        now = datetime(2026, 11, 19, 16, 0, tzinfo=UTC)
        with patch("portfolio.serializers.fx_rates.timezone.now", return_value=now):
            for day, status in (("2026-11-21", 400), ("2026-11-20", 200)):
                body = self.key | {"date": day, "rate": "7"}
                response = self.client.post(self.url, body, content_type="application/json")
                self.assertEqual(response.status_code, status)


class FxRateSettlementTests(TestCase):
    """修订和删除仅回补仍有依赖的估值及其后续收益。"""

    friday = date(2026, 11, 20)
    monday = date(2026, 11, 23)
    tuesday = date(2026, 11, 24)

    def setUp(self) -> None:
        """结算时保留一笔使用成交汇率 6 的美元持仓。"""
        self.client.force_login(User.objects.create_user("editor", email="editor@example.test"))
        self.url = reverse("portfolio:fx-rate-list")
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
        with patch("portfolio.domain.snapshots._refresh_return", side_effect=DataError):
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
            type="opening_balance", trade_date=self.monday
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
