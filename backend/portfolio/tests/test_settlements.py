"""文档中的成交回单、历史重算与总览验收案例。"""

from datetime import date, timedelta
from decimal import Decimal
from typing import Any
from unittest.mock import patch
from uuid import uuid4

from django.contrib.auth.models import User
from django.db import IntegrityError, connection, transaction
from django.db.migrations.executor import MigrationExecutor
from django.test import SimpleTestCase, TestCase, TransactionTestCase
from django.urls import reverse
from drf_spectacular.generators import SchemaGenerator

from channels.models import UserChannel
from portfolio.domain.ledger import load_ledger
from portfolio.domain.position import calculate_positions
from portfolio.domain.returns import annualized_return
from portfolio.management.commands.settle_snapshot import Command
from portfolio.models import (
    Asset,
    AssetPrice,
    DailySnapshot,
    FxRate,
    RedemptionCancellation,
    RedemptionReceipt,
    SIPPlan,
    Transaction,
)


class SettlementExamples(TestCase):
    """检查同一组交易在持仓、总览与快照上的可见结果。"""

    first = date(2026, 1, 5)
    second = date(2026, 1, 7)
    third = date(2026, 1, 9)

    def setUp(self) -> None:
        """每个场景使用独立账本。"""
        self.enterContext(
            patch("portfolio.views.overview.timezone.localdate", return_value=self.third)
        )
        self.user = User.objects.create_user("ledger", email="ledger@example.test")
        self.client.force_login(self.user)
        self.asset = Asset.objects.create(code="000111", name="测试基金")
        self.channel = UserChannel.objects.create(user=self.user, name="直销", type="direct")
        AssetPrice.objects.create(asset=self.asset, kind="nav", date=self.first, price=10)

    def order(
        self, kind: str, amount: int | Decimal | None, shares: int | None, **fields: Any
    ) -> Transaction:
        """创建带实际扣款日的申请或已入账的交易。"""
        defaults = dict(
            venue="otc", status="confirmed", trade_date=self.first, channel=self.channel
        )
        defaults.update(fields)
        return Transaction.objects.create(
            user=self.user, asset=self.asset, type=kind, amount=amount, shares=shares, **defaults
        )

    def summary(self) -> dict[str, Any]:
        """读取正常总览接口。"""
        return self.client.get(reverse("portfolio:summary")).json()

    def positions(self, **params: Any) -> dict[str, Any]:
        """读取正常持仓接口。"""
        return self.client.get(reverse("portfolio:position-list"), params).json()

    def settle(self, day: date) -> DailySnapshot:
        """结算或重算后从数据库读取快照。"""
        Command()._settle_user(self.user, day, force=True)
        return DailySnapshot.objects.get(user=self.user, date=day)

    def test_position_empty_reason_tracks_this_users_ledger(self) -> None:
        """空列表区分首次交易、无可用渠道、申购在途、已作废交易和隐藏的清仓行。"""
        other = User.objects.create_user("empty", email="empty@example.test")
        self.order("buy", 100, 10)
        self.client.force_login(other)
        self.assertEqual(self.positions()["empty_reason"], "no_active_channel")
        self.user = other
        self.channel = UserChannel.objects.create(user=other, name="银行")
        self.assertEqual(self.positions(group="channel")["empty_reason"], "no_transactions")
        pending = self.order("buy", 100, None, status="pending")
        self.assertEqual(self.positions()["empty_reason"], "in_transit")
        pending.status = Transaction.Status.VOIDED
        pending.save(update_fields=["status"])
        self.assertEqual(self.positions(include_zero="1")["empty_reason"], "no_settled_shares")
        self.order("buy", 100, 10)
        self.order("sell", 100, 10, fee=0, trade_date=self.second)
        for group in ("asset", "channel"):
            self.assertEqual(self.positions(group=group)["empty_reason"], "closed_hidden")
            closed = self.positions(group=group, include_zero="1")
            self.assertEqual(len(closed["results"]), 1)
            self.assertNotIn("empty_reason", closed)

    def test_summary_dates_follow_held_venue_and_currency(self) -> None:
        """空账本没有行情日期，持仓使用的旧净值和汇率不被其他行情覆盖。"""
        self.asset.currency, self.asset.is_listed = "USD", True
        self.asset.save()
        AssetPrice.objects.create(asset=self.asset, kind="nav", date=self.second, price=11)
        AssetPrice.objects.create(asset=self.asset, kind="close", date=self.third, price=20)
        FxRate.objects.create(base="USD", quote="CNY", date=self.first, rate=7)
        FxRate.objects.create(base="EUR", quote="CNY", date=self.third, rate=8)
        empty = self.summary()
        self.assertEqual(
            (empty["total_market_value"], empty["price_as_of"], empty["fx_as_of"]),
            ("0.00", None, None),
        )
        self.order("buy", 1000, 100, fx_rate=6)
        summary = self.summary()
        self.assertEqual(
            (summary["price_as_of"], summary["fx_as_of"]), (str(self.second), str(self.first))
        )
        self.assertEqual(
            (summary["total_market_value"], summary["cost_basis"], summary["total_gain"]),
            ("7700.00", "6000.00", "1700.00"),
        )
        self.order("sell", 1100, 100, fee=0, fx_rate=7, trade_date=self.third)
        closed = self.summary()
        self.assertEqual(
            (closed["total_gain"], closed["price_as_of"], closed["fx_as_of"]),
            ("1700.00", None, None),
        )

    def test_summary_keeps_unpriced_cost_separate_from_valued_returns(self) -> None:
        """净值过期不减少剩余成本，持仓收益率仍只使用能估值的持仓。"""
        self.order("opening_balance", Decimal("3184.98"), 2000)
        self.order("buy", 605, None, status="pending")
        stale = self.asset
        self.asset = Asset.objects.create(code="FRESH")
        self.order("buy", 6200, 620)
        AssetPrice.objects.create(asset=self.asset, kind="nav", date=self.third, price=11)

        summary = self.summary()
        self.assertEqual(summary["price_missing"], 1)
        self.assertEqual(summary["cost_basis"], "9384.98")
        self.assertEqual(summary["in_transit"], "605.00")
        self.assertEqual(summary["total_market_value"], "6820.00")
        totals = self.positions()["totals"]
        self.assertEqual(totals["remaining_cost"], "6200.00")
        self.assertEqual(totals["holding_gain"], "620.00")
        self.assertEqual(totals["holding_gain_pct"], "10.00")

        AssetPrice.objects.create(asset=stale, kind="nav", date=self.third, price="1.6000")
        refreshed = self.summary()
        self.assertEqual(refreshed["price_missing"], 0)
        self.assertEqual(refreshed["cost_basis"], summary["cost_basis"])
        self.assertEqual(refreshed["total_market_value"], "10020.00")

    def test_summary_counts_each_missing_asset_once(self) -> None:
        """同一基金跨场内外缺汇率或缺价，组合提示只数与有缺口的基金数一致。"""
        self.asset = Asset.objects.create(code="DUAL", currency="USD", is_listed=True)
        for venue in ("otc", "exchange"):
            self.order("buy", 1000, 100, fx_rate=6, venue=venue)
        summary = self.summary()
        self.assertEqual((summary["price_missing"], summary["fx_missing"]), (1, 1))
        self.assertEqual(summary["cost_basis"], "12000.00")
        AssetPrice.objects.create(asset=self.asset, kind="close", date=self.third, price=10)
        self.assertEqual(self.summary()["cost_basis"], "12000.00")
        FxRate.objects.create(base="USD", quote="CNY", date=self.third, rate=7)
        partial = self.summary()
        self.assertEqual((partial["price_missing"], partial["fx_missing"]), (1, 0))
        self.assertEqual(partial["total_market_value"], "7000.00")
        self.assertEqual(partial["cost_basis"], "12000.00")

    def test_summary_holding_days_start_at_settled_orders_trade_dates(self) -> None:
        """申购确认后回到买入日起算，排除仍在途的申请及其他已清仓资产。"""
        self.order("buy", 100, 1, trade_date=self.first - timedelta(days=30))
        self.order("sell", 100, 1, trade_date=self.first - timedelta(days=1), fee=0)
        self.asset = Asset.objects.create(code="ACTIVE")
        self.order("buy", 50, None, status="pending", trade_date=self.first - timedelta(days=10))
        buy = self.order("buy", 100, None, status="pending")
        summary = self.summary()
        self.assertEqual(summary["holding_days"], 0)
        self.assertEqual(summary["cost_basis"], "0.00")
        buy.status = "confirmed"
        buy.shares = Decimal(1)
        buy.confirm_date = self.first + timedelta(days=1)
        buy.save()
        self.assertEqual(self.summary()["holding_days"], (self.third - self.first).days)

    def test_rounded_return_crosses_seven_integer_digits(self) -> None:
        """分位浮盈使累计收益率进位时，总览、持仓行和详情均能输出两位小数。"""
        self.order("buy", 100, 1)
        self.order("cash_dividend", Decimal("999999.99"), 0)
        quote = AssetPrice.objects.create(asset=self.asset, kind="nav", date=self.third, price=100)
        detail = reverse("portfolio:asset-detail", args=[self.asset.code])
        for nav, expected in [
            (Decimal("100.0040"), "999999.99"),
            (Decimal("100.0050"), "1000000.00"),
        ]:
            with self.subTest(nav=nav):
                quote.price = nav
                quote.save()
                self.assertEqual(self.summary()["total_gain_pct"], expected)
                self.assertEqual(self.positions()["results"][0]["cumulative_gain_pct"], expected)
                self.assertEqual(
                    self.client.get(detail).json()["holdings"][0]["cumulative_gain_pct"], expected
                )

    def test_midstream_opening_uses_dated_market_value(self) -> None:
        """新增外币场内持仓按收盘价和估值汇率剔除，原有持仓当日收益仍可见。"""
        self.order("buy", 1000, 100)
        self.settle(self.first)
        AssetPrice.objects.create(asset=self.asset, kind="nav", date=self.second, price=11)
        self.asset = Asset.objects.create(code="LOF", currency="USD", is_listed=True)
        self.order("opening_balance", 30, 10, fx_rate=6, trade_date=self.second, venue="exchange")
        AssetPrice.objects.create(asset=self.asset, kind="nav", date=self.second, price=8)
        AssetPrice.objects.create(asset=self.asset, kind="close", date=self.second, price=5)
        FxRate.objects.create(base="USD", quote="CNY", date=self.third, rate=9)
        missing = self.settle(self.second)
        self.assertIsNone(missing.daily_gain)
        self.assertIn("汇率", missing.daily_gain_reason)
        FxRate.objects.create(base="USD", quote="CNY", date=self.second, rate=7)
        snap = self.settle(self.second)
        self.assertEqual((snap.total_market_value, snap.net_inflow), (1450, 0))
        self.assertEqual((snap.daily_gain, snap.daily_gain_pct), (100, 10))
        self.assertEqual(self.settle(self.third).daily_gain, 100)

    def test_intervening_opening_is_valued_on_its_own_date(self) -> None:
        """中间漏结一天，按建仓日价格扣除新增市值，并保留其后实际涨幅。"""
        self.order("buy", 1000, 100)
        self.settle(self.first)
        AssetPrice.objects.create(asset=self.asset, kind="nav", date=self.third, price=10)
        self.asset = Asset.objects.create(code="GAP")
        self.order("opening_balance", 150, 10, trade_date=self.second)
        self.order("buy", 200, 10, trade_date=self.second)
        AssetPrice.objects.create(asset=self.asset, kind="nav", date=self.third, price=21)
        self.assertIsNone(self.settle(self.third).daily_gain)
        AssetPrice.objects.create(asset=self.asset, kind="nav", date=self.second, price=20)
        snap = self.settle(self.third)
        self.assertEqual((snap.total_market_value, snap.net_inflow, snap.daily_gain), (1420, 0, 20))

    def test_same_day_disposal_still_requires_opening_mark(self) -> None:
        """新持仓当日即清仓，仍需开仓估值来分离资金变动。"""
        self.order("buy", 1000, 100)
        self.settle(self.first)
        self.asset = Asset.objects.create(code="NEW")
        self.order("opening_balance", 60, 10, trade_date=self.second)
        self.order("sell", 100, 10, trade_date=self.second, fee=0)
        self.assertIsNone(self.settle(self.second).daily_gain)
        AssetPrice.objects.create(asset=self.asset, kind="nav", date=self.second, price=9)
        self.assertEqual(self.settle(self.second).daily_gain, 10)

    def test_in_transit_return_scoped_through_confirmation_and_refund(self) -> None:
        """末日在途、部分确认和退款分别只计一次，详情只取本基金的资产与现金流。"""
        day = self.first + timedelta(days=365)
        self.order("buy", 1000, 100)
        AssetPrice.objects.create(asset=self.asset, kind="nav", date=day, price=10)
        pending = self.order("buy", 500, None, status="pending", trade_date=day)
        detail = reverse("portfolio:asset-detail", args=[self.asset.code])
        with patch("portfolio.views.overview.timezone.localdate", return_value=day):
            self.assertEqual(self.summary()["annualized_return"], "0.0000")
        other = Asset.objects.create(code="OTHER")
        Transaction.objects.create(
            user=self.user,
            asset=other,
            channel=self.channel,
            venue="otc",
            type="buy",
            amount=200,
            shares=2,
            status="confirmed",
            trade_date=self.first,
        )
        AssetPrice.objects.create(asset=other, kind="nav", date=day, price=200)
        with patch("portfolio.views.overview.timezone.localdate", return_value=day):
            self.assertEqual(self.summary()["in_transit"], "500.00")
            self.assertEqual(self.summary()["annualized_return"], "16.6667")
            self.assertEqual(self.client.get(detail).json()["annualized_return"], "0.0000")
            pending.status, pending.confirm_date = "confirmed", day
            pending.shares, pending.confirmed_amount = 40, 400
            pending.save()
            self.assertEqual(self.summary()["in_transit"], "0.00")
            self.assertEqual(self.client.get(detail).json()["annualized_return"], "0.0000")
            pending.status, pending.failed_on, pending.confirm_date = "failed", day, None
            pending.shares, pending.confirmed_amount = None, 0
            pending.save()
            self.assertEqual(self.client.get(detail).json()["annualized_return"], "0.0000")
            AssetPrice.objects.filter(asset=other).delete()
            self.assertIsNone(self.summary()["annualized_return"])
            self.assertEqual(self.client.get(detail).json()["annualized_return"], "0.0000")

    def test_asset_return_rounds_after_combining_channels(self) -> None:
        """跨渠道先合并未舍入市值，单资产详情和整个组合得到一致的终值。"""
        self.asset = Asset.objects.create(code="ROUND")
        day = self.first + timedelta(days=365)
        second = UserChannel.objects.create(user=self.user, name="渠道二")
        for channel in (self.channel, second):
            Transaction.objects.create(
                user=self.user,
                asset=self.asset,
                channel=channel,
                venue="otc",
                type="buy",
                status="confirmed",
                trade_date=self.first,
                amount=Decimal("0.01"),
                shares=1,
            )
        AssetPrice.objects.create(asset=self.asset, kind="nav", date=day, price=Decimal("0.0050"))
        with patch("portfolio.views.overview.timezone.localdate", return_value=day):
            summary = self.summary()
            detail = self.client.get(
                reverse("portfolio:asset-detail", args=[self.asset.code])
            ).json()
        self.assertEqual(summary["total_market_value"], "0.01")
        self.assertEqual(summary["annualized_return"], "-50.0000")
        self.assertEqual(detail["annualized_return"], summary["annualized_return"])

    def test_split_and_reverse_preserve_both_cost_pools(self) -> None:
        """按折算后净值重算两天快照，两种币种的成本、累计投入及收益均保持一致。"""
        self.asset.currency = "USD"
        self.asset.save()
        FxRate.objects.create(base="USD", quote="CNY", date=self.first, rate=7)
        self.order("opening_balance", 1000, 100, fx_rate=7, realized_gain=30)
        self.settle(self.first)
        for day, delta, price, units in [(self.second, 100, 5, 200), (self.third, -100, 10, 100)]:
            self.order("share_adjustment", 0, delta, trade_date=day, fx_rate=6)
            AssetPrice.objects.create(asset=self.asset, kind="nav", date=day, price=price)
            ledger = load_ledger(self.user, day)
            rows, totals = calculate_positions(self.user, day, ledger=ledger)
            row = rows[0]
            self.assertEqual((row.shares, row.cost_per_share), (units, price))
            self.assertEqual((row.remaining_cost_original, row.remaining_cost), (1000, 7000))
            self.assertEqual((totals.invested_cost, totals.realized_gain), (7000, 30))
            self.assertEqual(dict(ledger.investor_flows), {self.first: -7000})
            snap = self.settle(day)
            self.assertEqual((snap.daily_gain, snap.net_inflow, snap.remaining_cost), (0, 0, 7000))
        self.assertEqual(self.summary()["total_gain"], "30.00")

    def test_record_dated_foreign_actions_on_selected_venue(self) -> None:
        """同渠道双场所的三种录入可选历史持仓，成交汇率可以覆盖当日建议值。"""
        self.asset.currency, self.asset.is_listed = "USD", True
        self.asset.save()
        FxRate.objects.create(base="USD", quote="CNY", date=self.first, rate=7)
        for venue in ["otc", "exchange"]:
            self.order("buy", 1000, 100, venue=venue, fx_rate=6)
        self.order("sell", 1000, 100, venue="exchange", trade_date=self.third, fee=0)
        options = reverse("portfolio:holding-options")
        choices = self.client.get(options, {"trade_date": self.second.isoformat()}).json()
        self.assertEqual({row["venue"] for row in choices}, {"otc", "exchange"})
        self.assertEqual({row["valuation_fx_rate"] for row in choices}, {"7.000000"})
        self.assertEqual(
            len(self.client.get(options, {"trade_date": self.third.isoformat()}).json()), 1
        )
        url = reverse("portfolio:transaction-create")
        base = dict(
            asset_code=self.asset.code,
            channel_id=self.channel.pk,
            trade_date=str(self.second),
            venue="exchange",
            fx_rate="6.5",
        )
        for kind, values in [
            ("cash_dividend", {"amount": "10"}),
            ("reinvest_dividend", {"amount": "20", "shares": "2", "nav": "10"}),
            ("share_adjustment", {"shares": "1"}),
        ]:
            payload = dict(base, type=kind, client_request_id=str(uuid4()), **values)
            response = self.client.post(url, payload, content_type="application/json")
            self.assertEqual(response.status_code, 201, response.content)
            posted = response.json()
            self.assertEqual(
                (posted["venue"], posted["fx_rate"], posted["status"]),
                ("exchange", "6.500000", "confirmed"),
            )
            retry = self.client.post(url, payload, content_type="application/json")
            self.assertEqual((retry.status_code, retry.json()["id"]), (200, posted["id"]))
        rows, _ = calculate_positions(self.user, self.second)
        by_venue = {r.venue: r for r in rows}
        self.assertEqual(
            (by_venue["exchange"].shares, by_venue["exchange"].realized_gain), (103, 65)
        )
        self.assertEqual((by_venue["otc"].shares, by_venue["otc"].realized_gain), (100, 0))
        for rate in [None, "0", "-1"]:
            invalid = dict(base, type="cash_dividend", amount=1, fx_rate=rate)
            self.assertEqual(
                self.client.post(url, invalid, content_type="application/json").status_code, 400
            )
        stranger = User.objects.create_user("other", email="other@example.test")
        self.client.force_login(stranger)
        self.assertEqual(
            self.client.get(options, {"trade_date": self.second.isoformat()}).json(), []
        )
        invalid = dict(base, type="cash_dividend", amount=1)
        self.assertEqual(
            self.client.post(url, invalid, content_type="application/json").status_code, 400
        )

    def test_backdated_consolidation_respects_subsequent_reservations(self) -> None:
        """减少历史份额若与后续占用冲突则拒绝，刚好保留足额则允许。"""
        self.order("buy", 1000, 100)
        self.order("sell", None, 80, status="pending", trade_date=self.third)
        url = reverse("portfolio:transaction-create")
        payload = dict(
            type="share_adjustment",
            asset_code=self.asset.code,
            channel_id=self.channel.pk,
            venue="otc",
            trade_date=str(self.second),
            shares="-21",
        )
        conflict = self.client.post(url, payload, content_type="application/json")
        self.assertEqual(conflict.status_code, 409)
        self.assertIn(str(self.third), conflict.json()["detail"])
        self.assertFalse(Transaction.objects.filter(type="share_adjustment").exists())
        payload["shares"] = "-20"
        self.assertEqual(
            self.client.post(
                url, dict(payload, fx_rate=2), content_type="application/json"
            ).status_code,
            400,
        )
        result = self.client.post(url, payload, content_type="application/json")
        self.assertEqual(result.status_code, 201, result.content)
        self.assertEqual(result.json()["fx_rate"], "1.000000")
        self.assertEqual(calculate_positions(self.user, self.third)[0][0].available_shares, 0)

    def test_daily_sip_storage_and_frequency_changes(self) -> None:
        """每日忽略传入策略及扣款日，固定周期保留用户的 skip 或 postpone。"""
        base = dict(
            user=self.user, asset=self.asset, channel=self.channel, start_date=self.first, amount=10
        )
        for provided in ["skip", "postpone"]:
            plan = SIPPlan.objects.create(
                **base, frequency="daily", on_non_trading=provided, deduction_day=7
            )
            plan.refresh_from_db()
            self.assertEqual((plan.deduction_day, plan.on_non_trading), (None, "postpone"))
        for provided in ["skip", "postpone"]:
            plan = SIPPlan.objects.create(
                **base, frequency="weekly", deduction_day=3, on_non_trading=provided
            )
            plan.refresh_from_db()
            self.assertEqual((plan.deduction_day, plan.on_non_trading), (3, provided))
            plan.frequency = "daily"
            plan.save(update_fields=["frequency"])
            plan.refresh_from_db()
            self.assertEqual((plan.deduction_day, plan.on_non_trading), (None, "postpone"))

    def test_partial_then_full_redemption(self) -> None:
        """部分卖出用原投入算 15%；清仓后收益率仍有定义。"""
        self.order("buy", 1000, 100)
        self.order("sell", 600, 50, fee=0, confirm_date=self.second)
        AssetPrice.objects.create(asset=self.asset, kind="nav", date=self.second, price=11)
        summary, row = self.summary(), self.positions()["results"][0]
        self.assertEqual(
            (summary["total_gain_pct"], row["cumulative_gain_pct"]), ("15.00", "15.00")
        )
        self.assertEqual((summary["cost_basis"], row["holding_gain_pct"]), ("500.00", "10.00"))
        self.order("sell", 550, 50, net_proceeds=550, confirm_date=self.third)
        self.assertEqual(self.summary()["total_gain_pct"], "15.00")
        result = self.positions(include_zero=1)
        self.assertEqual((result["count"], result["totals"]["count"]), (1, 0))
        self.assertEqual(result["results"][0]["cumulative_gain_pct"], "15.00")

    def test_cumulative_return_keeps_fractional_cny_gains(self) -> None:
        """分红与浮盈先按未舍入金额汇总，唯一持仓与总览的累计收益率一致。"""
        self.asset.currency = "USD"
        self.asset.save()
        self.order("buy", 1, 1, fx_rate=6)
        self.order("cash_dividend", Decimal("0.01"), 0, fx_rate=Decimal("6.5432"))
        FxRate.objects.create(base="USD", quote="CNY", date=self.third, rate=6)
        quote = AssetPrice.objects.create(asset=self.asset, kind="nav", date=self.third, price=1)
        for nav, expected in [(Decimal("1"), "1.09"), (Decimal("1.0007"), "1.16")]:
            with self.subTest(nav=nav):
                quote.price = nav
                quote.save()
                summary, row = self.summary(), self.positions()["results"][0]
                self.assertEqual((summary["total_gain"], row["realized_gain"]), ("0.07", "0.07"))
                self.assertEqual(
                    (summary["total_gain_pct"], row["cumulative_gain_pct"]), (expected, expected)
                )
        self.order("sell", 1, 1, fx_rate=Decimal("6.0042"), trade_date=self.third, fee=0)
        self.assertEqual(self.summary()["total_gain_pct"], "1.16")
        self.asset = Asset.objects.create(code="SECOND", currency="USD")
        self.order("buy", 1, 1, fx_rate=6)
        AssetPrice.objects.create(asset=self.asset, kind="nav", date=self.third, price="1.0007")
        self.assertEqual(self.summary()["total_gain_pct"], "0.62")

    def test_summary_schema_covers_large_signed_returns(self) -> None:
        """总览契约允许缺失、大额及负收益，并声明各自输出的小数位数。"""
        schema = SchemaGenerator().get_schema(public=True)
        components = schema["components"]["schemas"]
        fields = components["Summary"]["properties"]
        empty = self.summary()
        for name in ("total_gain_pct", "annualized_return"):
            self.assertIsNone(empty[name])
            self.assertEqual(fields[name]["type"], "string")
            self.assertTrue(fields[name]["nullable"])
            self.assertNotRegex("1", fields[name]["pattern"])
        day = self.third
        buy = self.order("buy", 100, 100, trade_date=day - timedelta(days=1))
        price = AssetPrice.objects.create(asset=self.asset, kind="nav", date=day, price="1.02")
        annualized = self.summary()["annualized_return"]
        self.assertEqual(annualized, "137640.8292")
        self.assertRegex(annualized, fields["annualized_return"]["pattern"])
        buy.amount = Decimal("0.01")
        buy.save()
        cumulative = self.summary()["total_gain_pct"]
        self.assertEqual(cumulative, "1019900.00")
        self.assertRegex(cumulative, fields["total_gain_pct"]["pattern"])
        positions = self.positions(group="channel")
        self.assertEqual(positions["results"][0]["holding_gain_pct"], cumulative)
        self.assertEqual(positions["totals"]["holding_gain_pct"], cumulative)
        self.assertEqual(positions["channel_groups"][0]["subtotal"]["holding_gain_pct"], cumulative)
        for component, name in (
            ("Position", "holding_gain_pct"),
            ("Position", "cumulative_gain_pct"),
            ("PositionTotals", "holding_gain_pct"),
        ):
            self.assertEqual(components[component]["properties"][name], fields["total_gain_pct"])
        buy.amount, buy.trade_date, price.price = (
            Decimal(100),
            day - timedelta(days=365),
            Decimal("0.8"),
        )
        buy.save()
        price.save()
        negative = self.summary()
        for name, expected in (("total_gain_pct", "-20.00"), ("annualized_return", "-20.0000")):
            self.assertEqual(negative[name], expected)
            self.assertRegex(expected, fields[name]["pattern"])
            self.assertNotRegex(expected + "0", fields[name]["pattern"])

    def test_opening_and_reinvestment(self) -> None:
        """建账前收益只进入金额；再投只增加份额。"""
        AssetPrice.objects.create(asset=self.asset, kind="nav", date=self.third, price=10)
        self.order("opening_balance", 1000, 100, realized_gain=200)
        self.order("cash_dividend", 50, 0)
        self.assertEqual(
            (self.summary()["total_gain"], self.summary()["total_gain_pct"]), ("250.00", "5.00")
        )
        self.order("reinvest_dividend", 100, 10)
        row = self.positions()["results"][0]
        self.assertEqual(
            (row["remaining_cost"], row["shares"], row["cumulative_gain_pct"]),
            ("1000.00", "110.0000", "15.00"),
        )
        self.assertEqual(load_ledger(self.user, self.first).net_inflow, 0)

    def test_partial_buy_payment_and_confirmation_snapshots(self) -> None:
        """实扣含费、部分确认与应退款分日记账，重复结算结果一致。"""
        self.order("buy", 500, 30, nav=10, fee=2, confirmed_amount=302, confirm_date=self.second)
        self.settle(self.first - timedelta(days=1))
        paid, confirmed = self.settle(self.first), self.settle(self.second)
        self.assertEqual(
            (paid.net_inflow, paid.in_transit, paid.total_market_value, paid.daily_gain),
            (500, 500, 0, 0),
        )
        self.assertEqual(
            (
                confirmed.remaining_cost,
                confirmed.in_transit,
                confirmed.net_inflow,
                confirmed.daily_gain,
            ),
            (302, 0, -198, -2),
        )
        self.assertEqual(self.settle(self.second).daily_gain, -2)
        self.assertEqual(self.settle(self.third).net_inflow, 0)

    def test_paid_amount_includes_subscription_fee(self) -> None:
        """一千元实扣含五元费用，次日确认市值九百九十五元。"""
        self.order("buy", 1000, 100, fee=5, confirm_date=self.second)
        self.settle(self.first - timedelta(days=1))
        paid = self.settle(self.first)
        self.assertEqual((paid.net_inflow, paid.in_transit, paid.daily_gain), (1000, 1000, 0))
        AssetPrice.objects.create(asset=self.asset, kind="nav", date=self.second, price="9.95")
        snap = self.settle(self.second)
        self.assertEqual(
            (snap.net_inflow, snap.in_transit, snap.remaining_cost, snap.daily_gain),
            (0, 0, 1000, -5),
        )

    def test_same_day_partial_and_failed_payments(self) -> None:
        """同日扣款与部分确认或整笔失败时，退回应在当日合并。"""
        self.order("buy", 500, 30, confirmed_amount=300, confirm_date=self.first)
        self.order("buy", 500, None, status="failed", failed_on=self.first, confirmed_amount=0)
        self.settle(self.first - timedelta(days=1))
        snap = self.settle(self.first)
        self.assertEqual(
            (snap.net_inflow, snap.in_transit, snap.remaining_cost, snap.daily_gain),
            (300, 0, 300, 0),
        )

    def test_receipt_net_is_used_on_confirmation_with_or_without_fee(self) -> None:
        """确认日采用回单净款795元，费用未知或差一分均不改变收益与投资者现金流。"""
        self.order("buy", 750, 80)
        sell = self.order(
            "sell", Decimal("800.01"), 80, net_proceeds=795, fee=5, confirm_date=self.second
        )
        for fee in (Decimal("5"), None):
            sell.fee = fee
            sell.save(update_fields=["fee"])
            before = self.settle(self.first)
            self.assertEqual((before.total_market_value, before.in_transit), (800, 0))
            snap = self.settle(self.second)
            self.assertEqual((snap.net_inflow, snap.in_transit, snap.realized_gain), (-795, 0, 45))
            ledger = load_ledger(self.user, self.third)
            self.assertEqual(ledger.investor_flows[self.second], 795)
            self.assertEqual(ledger.net_inflow, 0)
            self.assertEqual(self.settle(self.third).in_transit, 0)

    def test_failed_subscription_and_voided_order(self) -> None:
        """申购失败按失败日全额应退，作废的扣款在任何日期均无影响。"""
        self.order("buy", 500, None, status="failed", failed_on=self.second, confirmed_amount=0)
        self.order("buy", 900, None, status="voided")
        for day, amount, transit in [
            (self.first, 500, 500),
            (self.second, -500, 0),
            (self.third, 0, 0),
        ]:
            with self.subTest(day=day):
                ledger = load_ledger(self.user, day)
                self.assertEqual((ledger.net_inflow, ledger.in_transit), (amount, transit))
                self.assertFalse(ledger.settlements)

    def test_failed_redemption_releases_reserved_shares(self) -> None:
        """零成交的赎回失败前占用份额，失败日起释放，始终按全额估值。"""
        self.order("opening_balance", 1000, 100)
        self.order("sell", 0, 80, status="failed", failed_on=self.second, fee=0, net_proceeds=0)
        for day, available in [(self.first, 20), (self.second, 100)]:
            rows, totals = calculate_positions(self.user, day)
            self.assertEqual((rows[0].available_shares, totals.market_value), (available, 1000))
            self.assertEqual(load_ledger(self.user, day).net_inflow, 0)

    def test_partial_receipts_across_dates(self) -> None:
        """延期占用未成交份额，每次成交用该张回单的净款、汇率与手续费。"""
        self.order("opening_balance", 1000, 100)
        order = self.order("sell", None, 80, status="pending")
        self.assertIsNone(order.fee)
        first = RedemptionReceipt.objects.create(
            transaction=order,
            client_request_id=uuid4(),
            confirm_date=self.second,
            shares=50,
            nav=10,
            amount=500,
            fee=None,
            net_proceeds=498,
            fx_rate=1,
            remainder="defer",
        )
        # A pending parent is sufficient for the completed part to enter the ledger.
        rows, _ = calculate_positions(self.user, self.second)
        self.assertEqual(
            (
                rows[0].shares,
                rows[0].available_shares,
                rows[0].fee_total,
                rows[0].missing_fee_count,
            ),
            (50, 20, None, 1),
        )
        self.assertEqual(self.settle(self.second).net_inflow, -498)
        AssetPrice.objects.create(asset=self.asset, kind="nav", date=self.third, price=11)
        last = RedemptionReceipt.objects.create(
            transaction=order,
            client_request_id=uuid4(),
            confirm_date=self.third,
            shares=30,
            nav=11,
            amount=330,
            fee=1,
            net_proceeds=329,
            fx_rate=1,
            remainder="complete",
        )
        Transaction.objects.filter(pk=order.pk).update(
            status="confirmed", confirm_date=self.third, amount=830, net_proceeds=827
        )
        rows, totals = calculate_positions(self.user, self.third)
        self.assertEqual(
            (
                rows[0].available_shares,
                rows[0].fee_total,
                rows[0].missing_fee_count,
                totals.remaining_cost,
                totals.invested_cost,
                totals.realized_gain,
            ),
            (20, 1, 1, 200, 1000, 27),
        )
        self.assertEqual(self.settle(self.third).net_inflow, -329)
        # Replay the earlier day after final confirmation without counting the parent.
        self.assertEqual(self.settle(self.second).net_inflow, -498)
        with self.assertRaises(IntegrityError), transaction.atomic():
            last.pk = None
            last.client_request_id = first.client_request_id
            last.save(force_insert=True)

    def test_cancel_deferred_remainder_without_a_second_fill(self) -> None:
        """单独取消只在平台取消日释放余量，净款和收益仍来自此前的成交。"""
        self.order("opening_balance", 1000, 100)
        order = self.order("sell", 300, 80, status="confirmed", fee=2, net_proceeds=298)
        RedemptionReceipt.objects.create(
            transaction=order,
            client_request_id=uuid4(),
            confirm_date=self.second,
            shares=30,
            nav=10,
            amount=300,
            fee=2,
            net_proceeds=298,
            fx_rate=1,
            remainder="defer",
        )
        RedemptionCancellation.objects.create(
            transaction=order,
            cancelled_on=self.third,
            released_shares=50,
            client_request_id=uuid4(),
        )
        for day, available, shares, inflow in (
            (self.first, 20, 100, 0),
            (self.second, 20, 70, -298),
            (self.third, 70, 70, 0),
        ):
            rows, _ = calculate_positions(self.user, day)
            self.assertEqual((rows[0].available_shares, rows[0].shares), (available, shares))
            self.assertEqual(load_ledger(self.user, day).net_inflow, inflow)
        with self.assertRaises(IntegrityError), transaction.atomic():
            RedemptionCancellation.objects.create(
                transaction=order,
                cancelled_on=self.third,
                released_shares=50,
                client_request_id=uuid4(),
            )

    def test_cancel_remainder_and_reported_zero_proceeds(self) -> None:
        """余量取消后可用，回单明确为零的净款不可回退到计算值。"""
        self.order("opening_balance", 1000, 100)
        order = self.order("sell", 300, 80, fee=2, confirm_date=self.second)
        RedemptionReceipt.objects.create(
            transaction=order,
            client_request_id=uuid4(),
            confirm_date=self.second,
            shares=30,
            nav=10,
            amount=300,
            fee=2,
            net_proceeds=0,
            fx_rate=1,
            remainder="cancel",
        )
        rows, totals = calculate_positions(self.user, self.third)
        self.assertEqual(
            (rows[0].available_shares, rows[0].shares, totals.realized_gain), (70, 70, -300)
        )
        self.assertEqual(self.settle(self.second).net_inflow, 0)

    def test_foreign_net_and_transfer_fee(self) -> None:
        """原币净款和转出费用各折成人民币一次。"""
        self.asset.currency = "USD"
        self.asset.save()
        self.order("buy", 100, 100, fx_rate=7)
        self.order("sell", 60, 50, fee=1, fx_rate=7, confirm_date=self.second)
        rows, _ = calculate_positions(self.user, self.second)
        self.assertEqual(rows[0].realized_gain, 63)
        self.order("transfer_out", 25, -25, fee=2, fx_rate=7, trade_date=self.third)
        other = UserChannel.objects.create(user=self.user, name="银行", type="bank")
        self.order("transfer_in", 25, 25, fx_rate=7, trade_date=self.third, channel=other)
        merged, totals = calculate_positions(self.user, self.third, group="asset")
        self.assertEqual(
            (merged[0].remaining_cost, totals.invested_cost, totals.realized_gain), (350, 700, 49)
        )
        self.assertEqual(load_ledger(self.user, self.third).investor_flows[self.third], -14)

    def test_backdated_purchase_revalues_both_transfer_legs(self) -> None:
        """补记转移前的买入后，两侧按同一成本结转，后续赎回按修正成本计收益。"""
        other = UserChannel.objects.create(user=self.user, name="银行", type="bank")
        AssetPrice.objects.create(asset=self.asset, kind="nav", date=self.third, price=10)
        pair = dict(transfer_group=uuid4(), trade_date=self.third)
        self.order("buy", 1000, 100)
        self.order("transfer_out", 500, -50, **pair)
        self.order("transfer_in", 500, 50, channel=other, **pair)
        self.assertEqual(self.settle(self.third).remaining_cost, 1000)
        self.order("buy", 2000, 100, trade_date=self.second)
        rows, totals = calculate_positions(self.user, self.third)
        self.assertEqual(
            {r.channel_id: (r.remaining_cost, r.invested_cost) for r in rows},
            {self.channel.pk: (2250, 2250), other.pk: (750, 750)},
        )
        self.assertEqual(totals.invested_cost, 3000)
        self.assertEqual(self.settle(self.third).remaining_cost, 3000)
        self.order("sell", 800, 50, channel=other, fee=0, trade_date=self.third)
        self.assertEqual(self.summary()["total_gain"], "-700.00")  # 浮亏 750，已实现 50。
        self.assertEqual(self.settle(self.third).realized_gain, 50)

    def test_chained_transfers_carry_both_currency_pools(self) -> None:
        """转入先写入也按同组转出配对，两段转移沿用原币和人民币成本池。"""
        self.asset.currency = "USD"
        self.asset.save()
        middle = UserChannel.objects.create(user=self.user, name="银行", type="bank")
        last = UserChannel.objects.create(user=self.user, name="券商", type="broker")
        first_pair = dict(transfer_group=uuid4(), trade_date=self.third, fx_rate=6)
        next_pair = dict(transfer_group=uuid4(), trade_date=self.third, fx_rate=6)
        self.order("buy", 100, 100, fx_rate=6)
        self.order("transfer_in", 50, 50, channel=middle, **first_pair)
        self.order("transfer_out", 50, -50, fee=1, **first_pair)
        self.order("transfer_out", 25, -25, channel=middle, **next_pair)
        self.order("transfer_in", 25, 25, channel=last, **next_pair)
        self.order("buy", 200, 100, fx_rate=8, trade_date=self.second)
        rows, totals = calculate_positions(self.user, self.third)
        self.assertEqual(
            {r.channel_id: (r.remaining_cost_original, r.remaining_cost) for r in rows},
            {
                self.channel.pk: (225, 1650),
                middle.pk: (Decimal("37.50"), 275),
                last.pk: (Decimal("37.50"), 275),
            },
        )
        self.assertEqual((totals.realized_gain, totals.invested_cost), (-6, 2200))

    def test_known_and_unreported_fees(self) -> None:
        """有已知费时列出已知合计和缺失笔数，明确的零费用属于已知。"""
        self.order("opening_balance", 1000, 100)
        self.order("sell", 100, 10, fee=2)
        self.order("sell", 100, 10, fee=3)
        missing = self.order("sell", 100, 10, net_proceeds=98)
        row = self.positions()["results"][0]
        self.assertEqual((row["fee_total"], row["missing_fee_count"]), ("5.00", 1))
        Transaction.objects.filter(pk=missing.pk).update(fee=0)
        row = self.positions()["results"][0]
        self.assertEqual((row["fee_total"], row["missing_fee_count"]), ("5.00", 0))

    def test_channel_fees_come_only_from_effective_fills(self) -> None:
        """三张真实回单跨渠道汇总，申请、未办余量及初始持仓不充当零费成交。"""
        bank = UserChannel.objects.create(user=self.user, name="银行")
        receipts = []
        for channel, fills in [(self.channel, 2), (bank, 1)]:
            self.order("opening_balance", 1000, 100, channel=channel)
            sell = self.order("sell", None, 40, status="pending", channel=channel)
            for _ in range(fills):
                receipts.append(
                    RedemptionReceipt.objects.create(
                        transaction=sell,
                        client_request_id=uuid4(),
                        confirm_date=self.second,
                        shares=10,
                        nav=10,
                        amount=100,
                        fee=None,
                        net_proceeds=98,
                        fx_rate=1,
                        remainder="defer",
                    )
                )
        cases: list[tuple[list[int | None], tuple[str | None, int]]] = [
            ([None, None, None], (None, 3)),
            ([2, 3, None], ("5.00", 1)),
            ([2, 3, 0], ("5.00", 0)),
        ]
        for fees, expected in cases:
            for receipt, known_fee in zip(receipts, fees, strict=True):
                RedemptionReceipt.objects.filter(pk=receipt.pk).update(fee=known_fee)
            row = self.positions()["results"][0]
            self.assertEqual((row["fee_total"], row["missing_fee_count"]), expected)
            self.assertEqual((row["shares"], row["available_shares"]), ("170.0000", "120.0000"))
            self.assertEqual(row["realized_gain"], "-6.00")

    def test_position_ratios_and_channel_totals_use_unrounded_amounts(self) -> None:
        """微小浮盈在金额展示前计算比率；切换拆合渠道不改变组合金额或各行占比。"""
        bank = UserChannel.objects.create(user=self.user, name="银行")
        for channel in (self.channel, bank):
            self.order("buy", 1, 1, channel=channel, confirm_date=self.second)
        AssetPrice.objects.create(asset=self.asset, kind="nav", price="1.0040", date=self.third)
        merged, page = self.positions(), self.positions(group="channel", page_size=100)
        self.assertEqual((len(page["channel_groups"]), len(page["results"])), (1, 1))
        self.assertEqual(page["count"], 2)
        self.assertEqual(merged["totals"]["market_value"], "2.01")
        self.assertEqual(page["totals"]["market_value"], self.summary()["total_market_value"])
        for key in ("holding_gain", "holding_gain_pct", "remaining_cost", "market_value"):
            self.assertEqual(page["totals"][key], merged["totals"][key])
        row, subtotal = page["results"][0], page["channel_groups"][0]["subtotal"]
        self.assertEqual((row["holding_gain"], row["holding_gain_pct"]), ("0.00", "0.40"))
        self.assertEqual((row["weight"], row["holding_days"]), ("50.00", 4))
        self.assertEqual(
            (subtotal["holding_gain_pct"], merged["totals"]["holding_gain_pct"]), ("0.40", "0.40")
        )

    def test_position_order_and_venue_gap_counts(self) -> None:
        """各场所选自身价格，缺汇价的行始终在有市值的行之后，已清仓不占缺口数。"""
        self.order("buy", 100, 10)
        AssetPrice.objects.create(asset=self.asset, kind="nav", date=self.third, price=11)
        other = UserChannel.objects.create(user=self.user, name="银行")
        self.asset = Asset.objects.create(code="USDLOF", currency="USD", is_listed=True)
        self.order("buy", 100, 10)
        self.order("buy", 100, 10, channel=other)
        self.order("buy", 100, 10, venue="exchange")
        AssetPrice.objects.create(asset=self.asset, kind="nav", date=self.second, price=2)
        self.asset = Asset.objects.create(code="CLOSED", currency="USD")
        self.order("buy", 100, 10)
        self.order("sell", 100, 10, fee=0)
        for ordering in ("market_value", "-market_value", "invalid", "--shares"):
            page = self.positions(ordering=ordering)
            self.assertEqual(page["results"][0]["market_value"], "110.00")
            self.assertEqual([r["market_value"] for r in page["results"][1:]], [None, None])
        full = self.positions(include_zero=True)
        self.assertEqual((full["count"], full["totals"]["count"]), (4, 3))
        self.assertEqual((full["totals"]["missing_price"], full["totals"]["missing_fx"]), (1, 2))
        self.assertEqual(full["totals"]["remaining_cost"], "100.00")
        otc = next(
            r for r in full["results"] if r["asset_code"] == "USDLOF" and r["venue"] == "otc"
        )
        self.assertEqual(
            (otc["price_date"], otc["market_value_original"]), (str(self.second), "40.00")
        )
        self.assertEqual(
            (otc["valuation_fx_rate"], otc["valuation_fx_date"], otc["weight"]), (None, None, None)
        )
        split = self.positions(group="channel")["totals"]
        self.assertEqual((split["count"], split["missing_price"], split["missing_fx"]), (4, 1, 3))
        FxRate.objects.create(base="USD", quote="CNY", date=self.first, rate=7)
        priced = self.positions(ordering="market_value")
        self.assertEqual([r["market_value"] for r in priced["results"]], ["110.00", "280.00", None])
        self.assertEqual(priced["results"][1]["valuation_fx_date"], str(self.first))
        self.assertEqual(
            [r["market_value"] for r in self.positions()["results"]], ["280.00", "110.00", None]
        )

    def test_cost_fx_rate_requires_foreign_cost_basis(self) -> None:
        """成本汇率使用实际剩余成本池；零成本或完全赎回后，只有人民币保留固定汇率。"""
        FxRate.objects.create(base="USD", quote="CNY", date=self.third, rate=8)
        for currency, trade_rate, zero_cost_rate in [("USD", 7, None), ("CNY", 1, "1.000000")]:
            self.asset = Asset.objects.create(code=currency, currency=currency)
            detail = reverse("portfolio:asset-detail", args=[currency])
            AssetPrice.objects.create(asset=self.asset, kind="nav", date=self.third, price=10)
            self.order("opening_balance", 0, 10, fx_rate=trade_rate)
            held = self.client.get(detail).json()["holdings"][0]
            self.assertEqual(held["cost_fx_rate"], zero_cost_rate)
            self.assertEqual(held["market_value"], "800.00" if currency == "USD" else "100.00")
            self.order("buy", 10, 1, fx_rate=trade_rate)
            self.assertEqual(self.positions()["results"][0]["cost_fx_rate"], f"{trade_rate:.6f}")
            self.order("sell", 110, 11, fee=0, fx_rate=trade_rate)
            for group in ("asset", "channel"):
                rows = self.positions(group=group, include_zero=True)["results"]
                closed = next(row for row in rows if row["asset_code"] == currency)
                self.assertEqual(
                    (closed["remaining_cost_original"], closed["cost_fx_rate"]),
                    ("0.00", zero_cost_rate),
                )
        field = SchemaGenerator().get_schema(public=True)["components"]["schemas"]["Position"]
        self.assertTrue(field["properties"]["cost_fx_rate"]["nullable"])

    def test_asset_venue_and_channel_subtotals(self) -> None:
        """按渠道分别结转成本，再并同场所；分页不拆渠道或改变合计。"""
        other = UserChannel.objects.create(user=self.user, name="银行", type="bank")
        self.order("buy", 1000, 100)
        self.order("buy", 2000, 100, channel=other)
        self.order("sell", 600, 50, channel=other, net_proceeds=600, confirm_date=self.second)
        self.order("buy", 100, 10, venue="exchange")
        AssetPrice.objects.create(asset=self.asset, kind="nav", date=self.third, price=10)
        AssetPrice.objects.create(asset=self.asset, kind="close", date=self.third, price=12)
        asset = self.positions()
        self.assertEqual(asset["count"], 2)
        otc = next(row for row in asset["results"] if row["venue"] == "otc")
        self.assertEqual(
            (otc["channel_id"], otc["shares"], otc["remaining_cost"], otc["realized_gain"]),
            (None, "150.0000", "2000.00", "-400.00"),
        )
        self.assertEqual((otc["fee_total"], otc["missing_fee_count"]), ("0.00", 1))
        a, b = (self.positions(group="channel", page=n) for n in (1, 2))
        self.assertEqual((len(a["results"]), len(b["results"]), a["count"]), (2, 1, 2))
        self.assertEqual(a["totals"], b["totals"])
        self.assertEqual(a["channel_groups"][0]["subtotal"]["market_value"], "1120.00")


class AnnualizedReturnExamples(SimpleTestCase):
    """XIRR uses dated investor flows expressed in percentage points."""

    def test_one_year_and_same_day(self) -> None:
        """A 10% gain over 365 days annualizes to 10%; one-day-only flows have no rate."""
        day = date(2025, 1, 1)
        flows = {day: Decimal(-1000)}
        self.assertEqual(annualized_return(flows, day + timedelta(days=365), Decimal(1100)), 10)
        self.assertEqual(annualized_return(flows, day + timedelta(days=365), Decimal(800)), -20)
        self.assertIsNone(annualized_return(flows, day, Decimal(1100)))


class SettlementMigrationTests(TransactionTestCase):
    """Upgrade legacy confirmed, pending and voided orders in the isolated test database."""

    before_settlements = [
        ("portfolio", "0002_tradingholiday_channel_dailysnapshot_fxrate_sipplan_and_more")
    ]
    merged = [("portfolio", "0003_settlement_receipts_and_sip_history")]

    def test_only_confirmed_otc_subscriptions_are_backfilled(self) -> None:
        """Preserve historical fees, dates and statuses while migrating old full confirmations."""
        executor = MigrationExecutor(connection)
        executor.migrate(self.before_settlements)
        self.addCleanup(
            lambda: MigrationExecutor(connection).migrate(executor.loader.graph.leaf_nodes())
        )
        old = executor.loader.project_state(self.before_settlements).apps
        user = User.objects.create_user("pre-migration", email="before@example.test")
        fund = old.get_model("portfolio", "Asset").objects.create(code="PRE0001", name="旧基金")
        channel = old.get_model("channels", "UserChannel").objects.create(
            user_id=user.pk, name="旧渠道"
        )
        orders = old.get_model("portfolio", "Transaction").objects
        for status in ("confirmed", "pending", "voided"):
            orders.create(
                user_id=user.pk,
                asset_id=fund.pk,
                channel_id=channel.pk,
                type="buy",
                venue="otc",
                status=status,
                trade_date=date(2025, 1, 1),
                amount=500,
                shares=50,
                fee=3,
            )
        sell = orders.create(
            user_id=user.pk,
            asset_id=fund.pk,
            channel_id=channel.pk,
            type="sell",
            venue="otc",
            status="confirmed",
            trade_date=date(2025, 1, 2),
            amount=100,
            shares=10,
            fee=0,
        )
        # The replay assertion below uses the current models and their related tables.
        MigrationExecutor(connection).migrate(executor.loader.graph.leaf_nodes())
        actual = {
            t.status: (t.confirmed_amount, t.confirm_date, t.fee)
            for t in Transaction.objects.filter(user=user, type="buy")
        }
        self.assertEqual(
            actual,
            {"confirmed": (500, None, 3), "pending": (None, None, 3), "voided": (None, None, 3)},
        )
        legacy_sell = Transaction.objects.get(pk=sell.pk)
        self.assertEqual(
            (legacy_sell.confirmed_amount, legacy_sell.net_proceeds, legacy_sell.fee),
            (None, None, 0),
        )
        rows, _ = calculate_positions(user, date(2025, 1, 2))
        self.assertEqual((rows[0].shares, rows[0].remaining_cost), (40, 400))

    def test_existing_daily_schedules_are_normalized(self) -> None:
        """既有每日计划的休市策略和扣款日统一，周定投的选择仍可照常执行。"""
        executor = MigrationExecutor(connection)
        latest = executor.loader.graph.leaf_nodes()
        executor.migrate(self.before_settlements)
        self.addCleanup(lambda: MigrationExecutor(connection).migrate(latest))
        old = executor.loader.project_state(self.before_settlements).apps
        user = User.objects.create_user("old-sip", email="old-sip@example.test")
        asset = old.get_model("portfolio", "Asset").objects.create(code="PRE")
        channel = old.get_model("channels", "UserChannel").objects.create(
            user_id=user.pk, name="旧渠道"
        )
        plans = old.get_model("portfolio", "SIPPlan").objects
        for frequency in ("daily", "weekly"):
            plans.create(
                user_id=user.pk,
                asset_id=asset.pk,
                channel_id=channel.pk,
                frequency=frequency,
                amount=100,
                start_date=date(2025, 1, 1),
                on_non_trading="skip",
                deduction_day=2,
            )
        MigrationExecutor(connection).migrate(self.merged)
        self.assertEqual(
            set(SIPPlan.objects.values_list("frequency", "on_non_trading", "deduction_day")),
            {("daily", "postpone", None), ("weekly", "skip", 2)},
        )
        with self.assertRaises(IntegrityError), transaction.atomic():
            SIPPlan.objects.filter(frequency="daily").update(on_non_trading="skip")
