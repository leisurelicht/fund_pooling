"""文档中的成交回单、历史重算与总览验收案例。"""

from datetime import date, timedelta
from decimal import Decimal
from typing import Any
from uuid import uuid4

from django.contrib.auth.models import User
from django.db import IntegrityError, connection, transaction
from django.db.migrations.executor import MigrationExecutor
from django.test import SimpleTestCase, TestCase, TransactionTestCase
from django.urls import reverse

from portfolio.domain.ledger import load_ledger
from portfolio.domain.position import calculate_positions
from portfolio.domain.returns import annualized_return
from portfolio.management.commands.settle_snapshot import Command
from portfolio.models import (
    Asset,
    AssetPrice,
    Channel,
    DailySnapshot,
    RedemptionReceipt,
    Transaction,
)


class SettlementExamples(TestCase):
    """检查同一组交易在持仓、总览与快照上的可见结果。"""

    first = date(2026, 1, 5)
    second = date(2026, 1, 7)
    third = date(2026, 1, 9)

    def setUp(self) -> None:
        """每个场景使用独立账本。"""
        self.user = User.objects.create_user("ledger", email="ledger@example.test")
        self.client.force_login(self.user)
        self.asset = Asset.objects.create(code="000111", name="测试基金")
        self.channel = Channel.objects.create(user=self.user, name="直销", type="direct")
        AssetPrice.objects.create(asset=self.asset, kind="nav", date=self.first, price=10)

    def order(
        self, kind: str, amount: int | None, shares: int | None, **fields: Any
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

    def test_opening_and_reinvestment(self) -> None:
        """建账前收益只进入金额；再投只增加份额。"""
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
        other = Channel.objects.create(user=self.user, name="银行", type="bank")
        self.order("transfer_in", 25, 25, fx_rate=7, trade_date=self.third, channel=other)
        merged, totals = calculate_positions(self.user, self.third, group="asset")
        self.assertEqual(
            (merged[0].remaining_cost, totals.invested_cost, totals.realized_gain), (350, 700, 49)
        )
        self.assertEqual(load_ledger(self.user, self.third).investor_flows[self.third], -14)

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

    def test_asset_venue_and_channel_subtotals(self) -> None:
        """按渠道分别结转成本，再并同场所；分页不拆渠道或改变合计。"""
        other = Channel.objects.create(user=self.user, name="银行", type="bank")
        self.order("buy", 1000, 100)
        self.order("buy", 2000, 100, channel=other)
        self.order("sell", 600, 50, channel=other, net_proceeds=600, confirm_date=self.second)
        self.order("buy", 100, 10, venue="exchange")
        AssetPrice.objects.create(asset=self.asset, kind="close", date=self.first, price=12)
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

    def test_only_confirmed_otc_subscriptions_are_backfilled(self) -> None:
        """Preserve historical fees, dates and statuses while migrating old full confirmations."""
        previous = [
            ("portfolio", "0002_tradingholiday_channel_dailysnapshot_fxrate_sipplan_and_more")
        ]
        current = [("portfolio", "0003_settlement_receipts_and_sip_history")]
        executor = MigrationExecutor(connection)
        executor.migrate(previous)
        self.addCleanup(lambda: MigrationExecutor(connection).migrate(current))
        old = executor.loader.project_state(previous).apps
        user = User.objects.create_user("pre-migration", email="before@example.test")
        fund = old.get_model("portfolio", "Asset").objects.create(code="PRE0001", name="旧基金")
        channel = old.get_model("portfolio", "Channel").objects.create(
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
        MigrationExecutor(connection).migrate(current)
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
