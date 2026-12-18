"""跟踪美元定投从首次备汇到成交、估值与日结补价的完整过程。"""

from datetime import date, datetime
from decimal import Decimal
from io import StringIO
from unittest.mock import patch

from django.contrib.auth.models import User
from django.core.management import call_command
from django.db import DataError, connection
from django.test import TransactionTestCase
from django.urls import reverse
from django.utils import timezone

from channels.models import UserChannel
from core.tests.clients import open_page
from market_data.calendar import SHANGHAI
from market_data.models import Asset, AssetPrice, FxRate
from market_data.providers import sources
from portfolio.domain.exposure import holding_intervals
from portfolio.domain.position import calculate_positions
from quote_sync.models import QuoteSyncState
from quote_sync.services import sync_quotes
from sips.models import SIPPlan
from snapshots.models import DailySnapshot, SnapshotRebuild
from snapshots.settlement import settle_day
from transactions.models import Transaction


class PlanValuationTests(TransactionTestCase):
    """交易保留扣款时汇率，日结与当前持仓使用估值日的行情。"""

    friday = date(2026, 11, 13)
    monday = date(2026, 11, 16)
    tuesday = date(2026, 11, 17)
    close = datetime(2026, 11, 17, 23, 55, tzinfo=SHANGHAI)

    def setUp(self) -> None:
        """没有持仓和任何初始行情的美元定投。"""
        self.user = User.objects.create_user("investor", email="investor@example.test")
        open_page(self.client, self.user)
        self.asset = Asset.objects.create(code="USD", name="美元基金", currency="USD", type="index")
        self.plan = SIPPlan.objects.create(
            user=self.user,
            asset=self.asset,
            channel=UserChannel.objects.create(user=self.user, name="银行"),
            start_date=self.monday,
            frequency="weekly",
            deduction_day=1,
            amount=100,
            end_type="by_count",
            end_count=1,
        )

    def test_first_debit_and_snapshot_backfill(self) -> None:
        """周五备汇，周一扣款，周二确认后补齐净值和估值汇率，重试不重复写入。"""
        self.enterContext(patch("snapshots.ranges.rebuild_through", return_value=self.tuesday))
        with (
            patch.object(sources, "fund_prices") as prices,
            patch.object(sources, "usd_cny_rates", return_value={self.friday: Decimal(7)}) as fx,
        ):
            call_command("settle_snapshot", "--sync", "--date", str(self.friday), stdout=StringIO())
            fx.assert_called_once_with({self.friday})
            prices.assert_not_called()
        for _ in range(2):
            call_command("generate_sip_orders", "--date", str(self.monday), stdout=StringIO())
        order = self.plan.transactions.get()
        self.assertEqual((order.status, order.fx_rate), (Transaction.Status.PENDING, 7))
        self.assertEqual(holding_intervals(self.user, self.monday), {})
        confirmed = self.client.post(
            reverse("transactions:confirm", args=[order.pk]),
            {"shares": "10", "nav": "10", "confirm_date": str(self.tuesday)},
            content_type="application/json",
        )
        self.assertEqual(confirmed.status_code, 200, confirmed.content)
        self.assertEqual(
            holding_intervals(self.user, self.tuesday),
            {self.asset.pk: [(self.tuesday, self.tuesday)]},
        )
        self.assertFalse(self.user.snapshots.filter(date__gte=self.monday).exists())

        def get_prices(asset: Asset, kind: str, days: set[date]) -> dict[date, Decimal]:
            self.assertFalse(connection.in_atomic_block)
            self.assertEqual((asset, kind), (self.asset, "nav"))
            self.assertIn(self.tuesday, days)
            snap = DailySnapshot.objects.get(user=self.user, date=self.tuesday)
            self.assertTrue(snap.price_dependencies.exists())
            self.assertTrue(snap.fx_dependencies.exists())
            return {self.tuesday: Decimal(11)}

        with (
            patch("quote_sync.services.timezone.now", return_value=self.close),
            patch.object(sources, "fund_prices", side_effect=get_prices) as prices,
            patch.object(sources, "usd_cny_rates", return_value={self.tuesday: Decimal(8)}) as fx,
        ):
            call_command("rebuild_snapshots")
            prices.assert_called_once()
            fx.assert_called_once_with({self.tuesday})
        self.assertFalse(SnapshotRebuild.objects.exists())
        self.assertEqual(AssetPrice.objects.get().provider, sources.NAV_PROVIDER)
        self.assertEqual(FxRate.objects.get(date=self.tuesday).provider, sources.FX_PROVIDER)
        order.refresh_from_db()
        snap = DailySnapshot.objects.get(user=self.user, date=self.tuesday)
        self.assertEqual((order.fx_rate, order.amount), (7, 100))
        self.assertEqual(self.plan.transactions.count(), 1)
        self.assertEqual(self.user.snapshots.get(date=self.monday).in_transit, 700)
        self.assertFalse(snap.price_dependencies.exists())
        self.assertFalse(snap.fx_dependencies.exists())
        self.assertEqual(
            (snap.total_market_value, snap.remaining_cost, snap.holding_gain), (880, 700, 180)
        )
        self.assertEqual(snap.daily_gain, 180)
        report = self.client.get(reverse("analytics:performance"), {"range": "all"}).json()
        self.assertEqual(report["points"][-1]["total_gain"], "180.00")
        _, totals = calculate_positions(self.user, self.tuesday, as_of=self.close)
        self.assertEqual(
            (totals.market_value, totals.holding_gain), (snap.total_market_value, snap.holding_gain)
        )
        with (
            patch.object(sources, "fund_prices") as prices,
            patch.object(sources, "usd_cny_rates") as fx,
        ):
            sync_quotes(self.user, as_of=self.close, manual=False)
            prices.assert_not_called()
            fx.assert_not_called()
        state = QuoteSyncState.objects.get(user=self.user)
        self.assertEqual((state.price_synced_at, state.fx_synced_at), (self.close, self.close))
        self.assertEqual(state.last_sync_failures, [])

    def test_retry_only_missing_debit_rate(self) -> None:
        """最新汇率不能代替早期扣款日的缺失汇率，补齐后由定投命令重跑原期。"""
        call_command("generate_sip_orders", "--date", str(self.monday), stdout=StringIO())
        self.assertEqual(self.plan.fx_skips.get().execution, self.monday)
        with patch.object(sources, "usd_cny_rates", return_value={self.tuesday: Decimal(8)}) as fx:
            result = sync_quotes(self.user, as_of=self.close, manual=False)
        fx.assert_called_once_with({self.monday, self.tuesday})
        self.assertEqual(result["fx"], {"success": 0, "failed": 1})
        state = QuoteSyncState.objects.get(user=self.user)
        self.assertIsNotNone(state.fx_synced_at)
        self.assertEqual([entry["date"] for entry in state.last_sync_failures], [str(self.monday)])
        call_command("generate_sip_orders", "--date", str(self.monday), stdout=StringIO())
        self.assertFalse(self.plan.transactions.exists())

        with patch.object(sources, "usd_cny_rates", return_value={self.monday: Decimal(7)}) as fx:
            result = sync_quotes(self.user, as_of=self.close, manual=False)
        fx.assert_called_once_with({self.monday})
        self.assertEqual(result["fx"], {"success": 1, "failed": 0})
        state.refresh_from_db()
        self.assertEqual(state.last_sync_failures, [])
        self.assertFalse(self.plan.transactions.exists())
        for _ in range(2):
            call_command("generate_sip_orders", "--date", str(self.monday), stdout=StringIO())
        order = self.plan.transactions.get()
        self.assertEqual((order.trade_date, order.fx_rate, order.amount), (self.monday, 7, 100))

    def test_shared_revisions_do_not_rebook_a_confirmed_debit(self) -> None:
        """另一账号修正扣款日和确认日行情，原定投扣款及成本应保持不变。"""
        self.enterContext(patch("django.utils.timezone.now", return_value=self.close))
        FxRate.objects.create(base="USD", quote="CNY", date=self.monday, rate=7)
        FxRate.objects.create(base="USD", quote="CNY", date=self.tuesday, rate=8)
        AssetPrice.objects.create(asset=self.asset, kind="nav", date=self.tuesday, price=11)
        call_command("generate_sip_orders", "--date", str(self.monday), stdout=StringIO())
        order = self.plan.transactions.get()
        confirmed = self.client.post(
            reverse("transactions:confirm", args=[order.pk]),
            {"shares": "10", "nav": "10", "confirm_date": str(self.tuesday)},
            content_type="application/json",
        )
        self.assertEqual(confirmed.status_code, 200, confirmed.content)
        call_command("rebuild_snapshots")
        self.assertEqual(self.user.snapshots.get(date=self.tuesday).daily_gain, 180)

        open_page(self.client, User.objects.create_user("editor", email="editor@example.test"))
        for day, rate in ((self.monday, 8), (self.tuesday, 9)):
            response = self.client.post(
                reverse("market_data:fx-rate-list"),
                {"date": str(day), "base": "USD", "quote": "CNY", "rate": rate},
                content_type="application/json",
            )
            self.assertEqual(response.status_code, 200, response.content)
        price = self.client.post(
            reverse("market_data:asset-prices", args=[self.asset.code]),
            {"date": str(self.tuesday), "kind": "nav", "price": "12"},
            content_type="application/json",
        )
        self.assertEqual(price.status_code, 200, price.content)
        self.assertEqual(
            self.client.get(reverse("snapshots:rebuild-status")).json()["status"], "idle"
        )
        self.assertEqual(SnapshotRebuild.objects.get().reprice_dates, [self.tuesday])
        call_command("rebuild_snapshots")
        call_command("generate_sip_orders", "--date", str(self.monday), stdout=StringIO())
        debit = self.plan.transactions.get()
        self.assertEqual((debit.pk, debit.amount, debit.fx_rate, debit.nav), (order.pk, 100, 7, 10))
        self.assertEqual(self.user.snapshots.get(date=self.monday).in_transit, 700)
        snap = self.user.snapshots.get(date=self.tuesday)
        _, totals = calculate_positions(self.user, self.tuesday, as_of=self.close)
        self.assertEqual(
            (snap.total_market_value, snap.remaining_cost, snap.daily_gain), (1080, 700, 380)
        )
        self.assertEqual((totals.market_value, totals.holding_gain), (1080, 380))
        self.assertFalse(SnapshotRebuild.objects.exists())

    def test_repair_failure_rolls_back_only_affected_source(self) -> None:
        """快照修复出错时，同批价格不能落库。汇率仍能同步，稍后只需重试价格。"""
        fund = Asset.objects.create(code="CNY", name="人民币基金", type="index")
        Transaction.objects.create(
            user=self.user,
            asset=fund,
            channel=self.plan.channel,
            type="buy",
            venue="otc",
            trade_date=self.tuesday,
            confirm_date=self.tuesday,
            confirmed_amount=100,
            amount=100,
            shares=10,
            status="confirmed",
        )
        settle_day(self.user, self.tuesday)
        snap = self.user.snapshots.get(date=self.tuesday)
        with (
            patch.object(sources, "fund_prices", return_value={self.tuesday: Decimal(11)}),
            patch.object(sources, "usd_cny_rates", return_value={self.tuesday: Decimal(8)}),
            patch("snapshots.repairs.refresh_return", side_effect=DataError("回补失败")),
        ):
            result = sync_quotes(self.user, as_of=self.close)
        self.assertEqual(result["price"]["failed"], 1)
        self.assertEqual(result["fx"], {"success": 1, "failed": 0})
        self.assertFalse(fund.prices.exists())
        snap.refresh_from_db()
        self.assertEqual(snap.missing_price, 1)
        self.assertTrue(snap.price_dependencies.exists())
        state = QuoteSyncState.objects.get(user=self.user)
        self.assertIsNone(state.price_synced_at)
        self.assertEqual(state.last_sync_failures, result["price"]["failures"])
        with (
            patch.object(sources, "fund_prices", return_value={self.tuesday: Decimal(11)}),
            patch.object(sources, "usd_cny_rates") as fx,
        ):
            sync_quotes(self.user, as_of=self.close)
            fx.assert_not_called()
        snap.refresh_from_db()
        state.refresh_from_db()
        self.assertEqual((snap.missing_price, snap.total_market_value), (0, 110))
        self.assertEqual(state.last_sync_failures, [])
        self.assertIsNotNone(state.price_synced_at)

    @timezone.override("Pacific/Kiritimati")
    def test_disclosure_day_is_the_shanghai_book_day(self) -> None:
        """显示时区已跨日时，同步不能提前纳入上海次日才成交的持仓。"""
        Transaction.objects.create(
            user=self.user,
            asset=self.asset,
            channel=self.plan.channel,
            type="buy",
            venue="otc",
            trade_date=date(2026, 11, 18),
            confirm_date=date(2026, 11, 18),
            confirmed_amount=10,
            amount=10,
            shares=1,
            status="confirmed",
        )
        with (
            patch.object(sources, "fund_prices") as prices,
            patch.object(sources, "usd_cny_rates", return_value={self.tuesday: Decimal(7)}),
        ):
            result = sync_quotes(self.user, as_of=self.close, manual=False)
        self.assertEqual(result["as_of"], self.close.isoformat())
        prices.assert_not_called()
