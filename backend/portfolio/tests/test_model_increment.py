"""产品历史规则、快照依赖与旧账本升级回归。"""

from datetime import date, datetime, time
from decimal import Decimal
from unittest.mock import patch
from uuid import uuid4

from django.contrib.auth.models import User
from django.db import IntegrityError, connection, transaction
from django.db.migrations.executor import MigrationExecutor
from django.test import TestCase, TransactionTestCase
from django.urls import reverse

from channels.models import UserChannel
from portfolio.domain.snapshots import settle_day, store_quotes
from portfolio.domain.valuation import SHANGHAI
from portfolio.models import (
    Asset,
    AssetPrice,
    AssetRule,
    DailySnapshot,
    DependencyScope,
    FxRate,
    RedemptionReceipt,
    SnapshotFxDependency,
    SnapshotPriceDependency,
    Transaction,
)


class RuleAndDependencyTests(TestCase):
    """独立维护产品确认、披露及估值依赖。"""

    def test_select_rules_by_effective_date(self) -> None:
        """产品类型与市场提供默认值，后发布的完整版本不会改变此前规则。"""
        fund = Asset.objects.create(code="QD", name="规则测试", type="qdii", market="US")
        first, second = date(2026, 1, 2), date(2026, 2, 1)
        AssetRule.objects.create(
            asset=fund,
            effective_from=first,
            announcement="公告一",
            cutoff_time=time(14, 30),
            confirmation_days=3,
            open_calendar="CN_US",
            nav_calendar="US",
            nav_lag_days=2,
            close_calendar="CN",
            close_lag_days=0,
        )
        AssetRule.objects.create(
            asset=fund, effective_from=second, announcement="公告二", confirmation_days=0
        )
        before = fund.rules_on(date(2026, 1, 1))
        self.assertEqual((before.confirmation_days, before.open_calendar), (2, "US"))
        self.assertIsNone(before.nav_lag_days)
        prior = fund.rules_on(first)
        self.assertEqual(
            (
                prior.cutoff_time,
                prior.confirmation_days,
                prior.open_calendar,
                prior.nav_calendar,
                prior.nav_lag_days,
                prior.close_calendar,
                prior.close_lag_days,
            ),
            (time(14, 30), 3, "CN_US", "US", 2, "CN", 0),
        )
        self.assertEqual(fund.rules_on(second).confirmation_days, 0)
        with self.assertRaises(IntegrityError), transaction.atomic():
            AssetRule.objects.create(asset=fund, effective_from=first, announcement="重复日期")
        with self.assertRaises(IntegrityError), transaction.atomic():
            AssetRule.objects.create(asset=fund, effective_from=date(2026, 3, 1), announcement="")
        domestic = Asset.objects.create(code="CN", type="index", market="CN")
        self.assertEqual(domestic.rules_on(first).confirmation_days, 1)

    def test_dependencies_keep_dates_and_distinguish_prior_baseline(self) -> None:
        """暂估快照可同时依赖多日行情，前序收益基准单独标记。"""
        day = date(2026, 1, 9)
        prior = date(2026, 1, 8)
        user = User.objects.create_user("dependencies", email="deps@example.test")
        fund = Asset.objects.create(code="USD", name="测试基金")
        snapshot = DailySnapshot.objects.create(
            user=user,
            date=day,
            total_market_value=100,
            remaining_cost=100,
            holding_gain=0,
            realized_gain=0,
            in_transit=0,
            net_inflow=0,
        )
        price = dict(snapshot=snapshot, asset=fund, kind="nav", date=prior)
        for scope in DependencyScope:
            SnapshotPriceDependency.objects.create(**price, scope=scope)
        fx = SnapshotFxDependency.objects.create(
            snapshot=snapshot, base="USD", quote="CNY", date=day, scope=DependencyScope.VALUATION
        )
        self.assertEqual(snapshot.price_dependencies.count(), 2)
        self.assertEqual(snapshot.fx_dependencies.get().pk, fx.pk)
        with self.assertRaises(IntegrityError), transaction.atomic():
            SnapshotPriceDependency.objects.create(**price, scope=DependencyScope.BASELINE)
        snapshot.delete()
        self.assertFalse(SnapshotFxDependency.objects.exists())
        self.assertFalse(SnapshotPriceDependency.objects.exists())

    def test_maintain_versions_in_asset_admin(self) -> None:
        """通过日常资产维护页面追加公告，旧版在提交时保持只读。"""
        admin = User.objects.create_superuser("rule-admin", email="rule-admin@example.test")
        self.client.force_login(admin)
        asset = Asset.objects.create(code="ADM", name="测试", type="index")
        url = reverse("admin:portfolio_asset_change", args=[asset.pk])
        fields = {
            "code": asset.code,
            "name": asset.name,
            "type": asset.type,
            "market": asset.market,
            "currency": asset.currency,
            "status": asset.status,
            "rules-TOTAL_FORMS": "1",
            "rules-INITIAL_FORMS": "0",
            "rules-0-effective_from": "2026-01-01",
            "rules-0-announcement": "公告一",
            "rules-0-confirmation_days": "2",
        }
        self.assertEqual(self.client.post(url, fields).status_code, 302)
        original = asset.rules.get()
        fields.update(
            {
                "rules-TOTAL_FORMS": "2",
                "rules-INITIAL_FORMS": "1",
                "rules-0-id": str(original.pk),
                "rules-0-confirmation_days": "6",
                "rules-1-effective_from": "2026-02-01",
                "rules-1-announcement": "公告二",
                "rules-1-confirmation_days": "3",
            }
        )
        self.assertEqual(self.client.post(url, fields).status_code, 302)
        self.assertEqual(asset.rules_on(date(2026, 1, 7)).confirmation_days, 2)
        self.assertEqual(asset.rules_on(date(2026, 2, 7)).confirmation_days, 3)


class IncrementMigrationTests(TransactionTestCase):
    """从含成交回单、在途扣款和待补快照的 0003 账本升级。"""

    def test_upgrade_only_marks_unclosed_days_and_preserves_unknown_amounts(self) -> None:
        """升级时保留已完成的历史快照，不用今天的计划金额填补历史空白。"""
        executor = MigrationExecutor(connection)
        latest = executor.loader.graph.leaf_nodes()
        previous = [("portfolio", "0011_sip_missing_rate")]
        executor.migrate(previous)
        self.addCleanup(lambda: MigrationExecutor(connection).migrate(latest))
        old = executor.loader.project_state(previous).apps
        user = User.objects.create_user("upgrade-snapshots", email="upgrade-snapshots@example.test")
        asset = old.get_model("portfolio", "Asset").objects.create(code="OLDUSD", currency="USD")
        channel = old.get_model("channels", "UserChannel").objects.create(
            user_id=user.pk, name="银行"
        )
        plan = old.get_model("portfolio", "SIPPlan").objects.create(
            user_id=user.pk,
            asset_id=asset.pk,
            channel_id=channel.pk,
            amount=800,
            frequency="daily",
            start_date=date(2026, 11, 1),
        )
        yesterday = date(2026, 11, 16)
        old.get_model("portfolio", "SIPMissingRate").objects.create(
            plan_id=plan.pk, scheduled=yesterday, execution=yesterday
        )
        for day in (yesterday, date(2026, 11, 17), date(2026, 11, 18)):
            old.get_model("portfolio", "DailySnapshot").objects.create(
                user_id=user.pk,
                date=day,
                total_market_value=100,
                remaining_cost=99,
                holding_gain=1,
                realized_gain=0,
                in_transit=0,
                net_inflow=0,
            )
        with patch(
            "django.utils.timezone.now", return_value=datetime(2026, 11, 17, 8, tzinfo=SHANGHAI)
        ):
            MigrationExecutor(connection).migrate(latest)
        rows = DailySnapshot.objects.filter(user=user).order_by("date")
        self.assertEqual(
            list(rows.values_list("pending_close", "total_market_value")),
            [(False, 100), (True, 100), (True, 100)],
        )
        upgraded = executor.loader.project_state(latest).apps
        self.assertIsNone(
            upgraded.get_model("portfolio", "SIPMissingRate").objects.get(plan_id=plan.pk).amount
        )

    def test_upgrade_keeps_history_and_unknown_application_dates(self) -> None:
        """完整比对迁移前后的旧记录，旧快照不推定行情依赖。"""
        executor = MigrationExecutor(connection)
        latest = executor.loader.graph.leaf_nodes()
        previous = [("portfolio", "0003_settlement_receipts_and_sip_history")]
        executor.migrate(previous)
        self.addCleanup(lambda: MigrationExecutor(connection).migrate(latest))
        old = executor.loader.project_state(previous).apps
        user = User.objects.create_user("old-rule-account", email="old-rule@example.test")
        asset = old.get_model("portfolio", "Asset").objects.create(code="PRE")
        channel = old.get_model("channels", "UserChannel").objects.create(
            user_id=user.pk, name="银行"
        )
        common = dict(user_id=user.pk, asset_id=asset.pk, channel_id=channel.pk, venue="otc")
        paid, confirmed = date(2026, 1, 2), date(2026, 1, 6)
        orders = old.get_model("portfolio", "Transaction").objects
        orders.create(**common, type="buy", trade_date=paid, amount=50, shares=None)
        sell = orders.create(
            **common,
            type="sell",
            trade_date=paid,
            confirm_date=confirmed,
            amount=100,
            net_proceeds=Decimal("99.99"),
            shares=10,
            status="confirmed",
        )
        receipts = old.get_model("portfolio", "RedemptionReceipt").objects
        receipts.create(
            transaction_id=sell.pk,
            client_request_id=uuid4(),
            confirm_date=confirmed,
            shares=10,
            nav=10,
            fx_rate=1,
            amount=100,
            fee=None,
            net_proceeds=Decimal("99.99"),
            remainder="complete",
        )
        snapshots = old.get_model("portfolio", "DailySnapshot").objects
        snapshots.create(
            user_id=user.pk,
            date=confirmed,
            missing_fx=1,
            total_market_value=500,
            remaining_cost=100,
            holding_gain=50,
            realized_gain=100,
            in_transit=50,
            net_inflow=0,
        )
        before_orders = list(orders.order_by("pk").values())
        before_receipt = receipts.values().get()
        before_snapshot = snapshots.values().get()
        MigrationExecutor(connection).migrate(latest)
        self.assertEqual(
            list(Transaction.objects.order_by("pk").values()),
            [dict(row, effective_application_date=None) for row in before_orders],
        )
        self.assertEqual(
            RedemptionReceipt.objects.values().get(),
            dict(
                before_receipt,
                request_fingerprint="",
                result_version=None,
                legacy_defaults={
                    field: str(before_orders[1][field])
                    if before_orders[1][field] is not None
                    else None
                    for field in ("nav", "fee", "fx_rate")
                },
            ),
        )
        self.assertEqual(
            DailySnapshot.objects.values().get(),
            dict(before_snapshot, return_inputs=None, valuation_inputs=None, pending_close=False),
        )
        self.assertFalse(SnapshotFxDependency.objects.exists())
        self.assertFalse(AssetRule.objects.exists())

    def test_old_numeric_gain_freezes_across_inserted_snapshot(self) -> None:
        """A real 0004 ledger keeps its original adjustment through 0005 and later edits."""
        fri, mon, tue = (date(2026, 11, d) for d in (20, 23, 24))
        executor = MigrationExecutor(connection)
        latest = executor.loader.graph.leaf_nodes()
        target = [("portfolio", "0004_product_rules_and_settlement_dependencies")]
        executor.migrate(target)
        self.addCleanup(lambda: MigrationExecutor(connection).migrate(latest))
        historical = executor.loader.project_state(target).apps
        old_prices = historical.get_model("portfolio", "AssetPrice").objects
        old = executor.loader.project_state(target).apps
        user = User.objects.create_user("pre-inputs", email="pre@example.test")
        ambiguous = User.objects.create_user("uncertain", email="uncertain@example.test")
        asset = Asset.objects.create(code="PRE5", type="index")
        for day, p in ((fri, 10), (mon, 11), (tue, 12)):
            old_prices.create(asset_id=asset.pk, date=day, kind="nav", price=p)
        for owner in (user, ambiguous):
            channel = historical.get_model("channels", "UserChannel").objects.create(
                user_id=owner.pk, name="直销"
            )
            order = dict(
                user=owner, asset=asset, channel_id=channel.pk, venue="otc", status="confirmed"
            )
            Transaction.objects.create(**order, type="buy", trade_date=fri, amount=1000, shares=100)
            if owner == ambiguous:
                # An old transaction may lie on either side of a subsequently split interval.
                Transaction.objects.create(
                    **order, type="cash_dividend", trade_date=mon, amount=30, shares=0
                )
            for day, value, gain, inflow in ((fri, 1000, None, 1000), (tue, 1200, 200, 0)):
                old.get_model("portfolio", "DailySnapshot").objects.create(
                    user_id=owner.pk,
                    date=day,
                    total_market_value=value,
                    remaining_cost=1000,
                    holding_gain=value - 1000,
                    realized_gain=0,
                    in_transit=0,
                    net_inflow=inflow,
                    daily_gain=gain,
                )
        MigrationExecutor(connection).migrate(latest)
        Transaction.objects.create(
            user=user,
            asset=asset,
            channel=UserChannel.objects.get(user=user),
            venue="otc",
            status="confirmed",
            type="cash_dividend",
            trade_date=tue,
            amount=75,
            shares=0,
        )
        for owner in (user, ambiguous):
            settle_day(owner, mon)
        snap = DailySnapshot.objects.get(user=user, date=tue)
        self.assertEqual((snap.total_market_value, snap.daily_gain), (1200, 100))
        snap = DailySnapshot.objects.get(user=ambiguous, date=tue)
        self.assertIsNone(snap.daily_gain)
        self.assertIn("重算区间", snap.daily_gain_reason)
        settle_day(user, tue, force=True)
        self.assertEqual(DailySnapshot.objects.get(user=user, date=tue).daily_gain, 175)
        settle_day(ambiguous, tue, force=True)
        self.assertEqual(DailySnapshot.objects.get(user=ambiguous, date=tue).daily_gain, 100)

    def check_upgrade_and_quote_repair(self, *, missing_price: bool) -> None:
        """Recover a pre-0005 exposure only from evidence available at the old valuation."""
        fri, mon, tue, wed = (date(2026, 11, n) for n in (20, 23, 24, 25))
        executor = MigrationExecutor(connection)
        latest = executor.loader.graph.leaf_nodes()
        target = [("portfolio", "0004_product_rules_and_settlement_dependencies")]
        executor.migrate(target)
        self.addCleanup(lambda: MigrationExecutor(connection).migrate(latest))
        historical = executor.loader.project_state(target).apps
        old_prices = historical.get_model("portfolio", "AssetPrice").objects
        old_rates = historical.get_model("portfolio", "FxRate").objects
        historical_snapshot = executor.loader.project_state(target).apps.get_model(
            "portfolio", "DailySnapshot"
        )
        user = User.objects.create_user("book", email="book@example.test")
        other = User.objects.create_user("other", email="other@example.test")
        cash = Asset.objects.create(code="BASE")
        fund = Asset.objects.create(code="USD", currency="USD")
        other_fund = Asset.objects.create(code="OTHER")
        channel = historical.get_model("channels", "UserChannel").objects.create(
            user_id=user.pk, name="账户"
        )
        other_channel = historical.get_model("channels", "UserChannel").objects.create(
            user_id=other.pk, name="账户"
        )
        order = dict(type="buy", status="confirmed", venue="otc")
        Transaction.objects.create(
            **order,
            user=user,
            channel_id=channel.pk,
            asset=cash,
            amount=1000,
            shares=100,
            trade_date=fri,
        )
        Transaction.objects.create(
            **order,
            user=user,
            channel_id=channel.pk,
            asset=fund,
            amount=100,
            shares=10,
            fx_rate=7,
            trade_date=mon,
        )
        Transaction.objects.create(
            **order,
            user=other,
            channel_id=other_channel.pk,
            asset=other_fund,
            amount=10,
            shares=1,
            trade_date=fri,
        )
        for day in (fri, mon, tue):
            old_prices.create(asset_id=cash.pk, date=day, kind="nav", price=10)
        if not missing_price:
            old_prices.create(asset_id=fund.pk, date=mon, kind="nav", price=11)
        old_prices.create(asset_id=fund.pk, date=tue, kind="nav", price=12)
        old_rates.create(base="USD", quote="CNY", date=tue, rate=8)
        fields = dict(holding_gain=0, realized_gain=0, in_transit=0)
        historical_snapshot.objects.create(
            user_id=user.pk,
            date=fri,
            total_market_value=1000,
            remaining_cost=1000,
            net_inflow=1000,
            **fields,
        )
        historical_snapshot.objects.create(
            user_id=user.pk,
            date=mon,
            total_market_value=1000,
            remaining_cost=1000,
            net_inflow=700,
            missing_price=int(missing_price),
            missing_fx=int(not missing_price),
            daily_gain_reason="当日缺价格，涨跌无法计算"
            if missing_price
            else "当日缺汇率，涨跌无法计算",
            **fields,
        )
        historical_snapshot.objects.create(
            user_id=user.pk,
            date=tue,
            total_market_value=1960,
            remaining_cost=1700,
            holding_gain=260,
            realized_gain=0,
            in_transit=0,
            net_inflow=0,
            daily_gain_reason="前一日快照缺数据",
        )
        historical_snapshot.objects.create(
            user_id=other.pk,
            date=mon,
            total_market_value=0,
            remaining_cost=0,
            net_inflow=0,
            missing_price=1,
            **fields,
        )
        MigrationExecutor(connection).migrate(latest)

        def snap(owner: User, day: date) -> DailySnapshot:
            return DailySnapshot.objects.get(user=owner, date=day)

        # A post-upgrade historical entry is outside all original snapshots.
        Transaction.objects.create(
            **order,
            user=user,
            channel_id=channel.pk,
            asset=fund,
            amount=100,
            shares=10,
            fx_rate=7,
            trade_date=mon,
        )
        store_quotes(
            prices=[
                AssetPrice(asset=fund, date=mon, kind="close", price=99),
                AssetPrice(asset=fund, date=wed, kind="nav", price=99),
            ]
        )
        self.assertIsNone(snap(user, mon).valuation_inputs)
        price = AssetPrice(asset=fund, date=mon, kind="nav", price=11)
        rate = FxRate(base="USD", quote="CNY", date=mon, rate=7)
        if missing_price:
            store_quotes(prices=[price])
            self.assertEqual((snap(user, mon).missing_price, snap(user, mon).missing_fx), (0, 1))
        store_quotes(rates=[rate])
        for _ in range(2):
            repaired = snap(user, mon)
            self.assertEqual(
                (
                    repaired.total_market_value,
                    repaired.daily_gain,
                    repaired.missing_fx,
                    repaired.missing_price,
                    repaired.net_inflow,
                ),
                (1770, 70, 0, 0, 700),
            )
            self.assertEqual(
                (snap(user, tue).total_market_value, snap(user, tue).daily_gain), (1960, 190)
            )
            self.assertIsNone(snap(other, mon).valuation_inputs)
            self.assertEqual(snap(other, mon).missing_price, 1)
            store_quotes(prices=[price], rates=[rate])

    def test_upgrade_backfills_missing_price_and_fx(self) -> None:
        """A legacy unpriced USD holding and its successor are repaired in two deliveries."""
        self.check_upgrade_and_quote_repair(missing_price=True)

    def test_upgrade_backfills_fx_alone(self) -> None:
        """A legacy FX-only hole recovers using its own saved price and frozen ledger."""
        self.check_upgrade_and_quote_repair(missing_price=False)

    def test_upgrade_applies_price_expiry_when_fx_and_prices_arrive(self) -> None:
        """Old marks reconcile the saved book; its third missed disclosure expires on repair."""
        fri, tue, wed = (date(2026, 11, n) for n in (20, 24, 25))
        executor = MigrationExecutor(connection)
        latest = executor.loader.graph.leaf_nodes()
        target = [("portfolio", "0004_product_rules_and_settlement_dependencies")]
        executor.migrate(target)
        self.addCleanup(lambda: MigrationExecutor(connection).migrate(latest))
        historical = executor.loader.project_state(target).apps
        old_prices = historical.get_model("portfolio", "AssetPrice").objects
        old_snapshot = executor.loader.project_state(target).apps.get_model(
            "portfolio", "DailySnapshot"
        )
        user = User.objects.create_user("old-fx-gap", email="fx@example.test")
        channel = historical.get_model("channels", "UserChannel").objects.create(
            user_id=user.pk, name="测试账户"
        )
        foreign = Asset.objects.create(code="FOREIGN", currency="USD")
        domestic = Asset.objects.create(code="DOMESTIC")
        for asset, shares, price in ((foreign, 100, 10), (domestic, 10, 5)):
            Transaction.objects.create(
                user=user,
                channel_id=channel.pk,
                asset=asset,
                trade_date=fri,
                type="buy",
                status="confirmed",
                venue="otc",
                shares=shares,
                amount=shares * price,
            )
            old_prices.create(asset_id=asset.pk, date=fri, kind="nav", price=price)
        for day in (tue, wed):
            old_snapshot.objects.create(
                user_id=user.pk,
                date=day,
                total_market_value=50,
                remaining_cost=50,
                holding_gain=0,
                realized_gain=0,
                in_transit=0,
                net_inflow=0,
                missing_fx=1,
                daily_gain_reason="当日缺汇率，涨跌无法计算",
            )
        MigrationExecutor(connection).migrate(latest)

        def valuation(day: date) -> tuple[Decimal, int, int]:
            snap = DailySnapshot.objects.get(user=user, date=day)
            return snap.total_market_value, snap.missing_price, snap.missing_fx

        for first in ("fx", "nav", "batch"):
            with self.subTest(first=first), transaction.atomic():
                rates = [FxRate(base="USD", quote="CNY", date=tue, rate=7)]
                prices = [AssetPrice(asset=foreign, kind="nav", date=wed, price=11)]
                if first == "fx":
                    store_quotes(rates=rates)
                    self.assertEqual(valuation(tue), (7050, 0, 0))
                    self.assertEqual(valuation(wed), (0, 2, 0))
                    store_quotes(prices=prices)
                elif first == "nav":
                    store_quotes(prices=prices)
                    self.assertEqual(valuation(wed), (0, 1, 1))
                    store_quotes(rates=rates)
                else:
                    store_quotes(prices=prices, rates=rates)
                self.assertEqual(valuation(tue), (7050, 0, 0))
                self.assertEqual(valuation(wed), (7700, 1, 0))
                store_quotes(prices=[AssetPrice(asset=domestic, kind="nav", date=wed, price=6)])
                self.assertEqual(valuation(wed), (7760, 0, 0))
                settle_day(user, wed, force=True)
                self.assertEqual(valuation(wed), (7760, 0, 0))
                transaction.set_rollback(True)

    def upgrade_opening_books(self) -> list[tuple[User, Asset, date]]:
        """Upgrade two books with an unsettled FX baseline and different opening dates."""
        fri, tue, wed, thu = (date(2026, 11, n) for n in (20, 24, 25, 26))
        following, saturday = (date(2026, 11, n) for n in (27, 28))
        executor = MigrationExecutor(connection)
        latest = executor.loader.graph.leaf_nodes()
        target = [("portfolio", "0004_product_rules_and_settlement_dependencies")]
        executor.migrate(target)
        self.addCleanup(lambda: MigrationExecutor(connection).migrate(latest))
        historical = executor.loader.project_state(target).apps
        old_prices = historical.get_model("portfolio", "AssetPrice").objects
        old_rates = historical.get_model("portfolio", "FxRate").objects
        old = executor.loader.project_state(target).apps.get_model("portfolio", "DailySnapshot")
        usd = Asset.objects.create(code="USD-BASE", currency="USD")
        for day in (tue, thu, following):
            old_prices.create(asset_id=usd.pk, kind="nav", date=day, price=10)
        old_rates.create(base="USD", quote="CNY", date=thu, rate=7)
        old_rates.create(base="USD", quote="CNY", date=following, rate=7)
        cases = []
        for entry, closing_nav in ((wed, 12), (thu, 10)):
            user = User.objects.create_user(str(entry), email=f"{entry}@example.test")
            channel = historical.get_model("channels", "UserChannel").objects.create(
                user_id=user.pk, name="旧账本"
            )
            fund = Asset.objects.create(code=f"OPEN-{entry.day}")
            order = dict(user=user, channel_id=channel.pk, status="confirmed", venue="otc")
            Transaction.objects.create(
                **order, asset=usd, type="buy", trade_date=fri, amount=1000, shares=100, fx_rate=7
            )
            Transaction.objects.create(
                **order, asset=fund, type="opening_balance", trade_date=entry, amount=100, shares=10
            )
            old_prices.create(asset_id=fund.pk, kind="nav", date=fri, price=10)
            if entry < thu:
                old_prices.create(asset_id=fund.pk, kind="nav", date=thu, price=closing_nav)
            fields = dict(user_id=user.pk, realized_gain=0, in_transit=0, net_inflow=0)
            old.objects.create(
                **fields,
                date=tue,
                total_market_value=0,
                missing_fx=1,
                remaining_cost=0,
                holding_gain=0,
                daily_gain_reason="当日缺汇率，涨跌无法计算",
            )
            value = 7000 + closing_nav * 10
            old.objects.create(
                **fields,
                date=thu,
                total_market_value=value,
                remaining_cost=7100,
                holding_gain=value - 7100,
                daily_gain_reason="前一日快照缺数据",
            )
            old_prices.create(asset_id=fund.pk, kind="nav", date=following, price=15)
            for day, gain in ((following, 7150 - value), (saturday, 0)):
                old.objects.create(
                    **fields,
                    date=day,
                    total_market_value=7150,
                    remaining_cost=7100,
                    holding_gain=50,
                    daily_gain=gain,
                )
            cases.append((user, fund, entry))
        MigrationExecutor(connection).migrate(latest)
        return cases

    def test_upgrade_revalues_openings_on_and_between_snapshot_dates(self) -> None:
        """Repair closing, opening and successor marks in each quote arrival order."""
        tue, wed, thu, following, saturday = (date(2026, 11, n) for n in (24, 25, 26, 27, 28))
        cases = self.upgrade_opening_books()
        untouched = list(DailySnapshot.objects.filter(date=saturday).order_by("pk").values())
        for first in ("fx", "nav", "batch"):
            with self.subTest(first=first), transaction.atomic():
                rates = [FxRate(base="USD", quote="CNY", date=tue, rate=7)]
                prices = [
                    AssetPrice(asset=fund, kind="nav", date=entry, price=11)
                    for _, fund, entry in cases
                ]
                if first == "fx":
                    store_quotes(rates=rates)
                    for user, fund, entry in cases:
                        snap = DailySnapshot.objects.get(user=user, date=thu)
                        self.assertEqual(snap.total_market_value, 7120 if entry == wed else 7000)
                        self.assertEqual(snap.missing_price, int(entry == thu))
                        self.assertIsNone(snap.daily_gain)
                        self.assertEqual(snap.daily_gain_reason, "初始持仓缺少估值价格或汇率")
                        dependency = dict(asset=fund, kind="nav", date=entry)
                        self.assertTrue(
                            snap.price_dependencies.filter(
                                scope=DependencyScope.BASELINE, **dependency
                            ).exists()
                        )
                        following_snap = DailySnapshot.objects.get(user=user, date=following)
                        self.assertEqual(
                            snap.price_dependencies.filter(
                                scope=DependencyScope.VALUATION, **dependency
                            ).exists(),
                            entry == thu,
                        )
                        self.assertEqual(
                            following_snap.price_dependencies.filter(
                                scope=DependencyScope.BASELINE, **dependency
                            ).exists(),
                            entry == thu,
                        )
                        with transaction.atomic():
                            settle_day(user, thu, force=True)
                            explicit = DailySnapshot.objects.get(pk=snap.pk)
                            self.assertEqual(explicit.return_inputs, snap.return_inputs)
                            self.assertEqual(explicit.daily_gain_reason, snap.daily_gain_reason)
                            transaction.set_rollback(True)
                    store_quotes(prices=prices)
                elif first == "nav":
                    store_quotes(prices=prices)
                    store_quotes(rates=rates)
                else:
                    store_quotes(prices=prices, rates=rates)
                # Replay of the same quotes leaves every completed valuation/return in place.
                store_quotes(prices=prices, rates=rates)
                for user, fund, entry in cases:
                    final_value = 7120 if entry == wed else 7110
                    for day, expected in (
                        (thu, (final_value, final_value - 7110)),
                        (following, (7150, 7150 - final_value)),
                    ):
                        snap = DailySnapshot.objects.get(user=user, date=day)
                        self.assertEqual((snap.total_market_value, snap.daily_gain), expected)
                        self.assertEqual(snap.daily_gain_reason, "")
                        self.assertFalse(
                            snap.price_dependencies.filter(asset=fund, date=entry).exists()
                        )
                        settle_day(user, day, force=True)
                        snap.refresh_from_db()
                        self.assertEqual((snap.total_market_value, snap.daily_gain), expected)
                self.assertEqual(
                    list(DailySnapshot.objects.filter(date=saturday).order_by("pk").values()),
                    untouched,
                )
                transaction.set_rollback(True)

    def upgrade_null_return_books(self) -> dict[str, User]:
        """Create actual 0004 books containing each kind of transfer exclusion or no baseline."""
        fri, mon, tue, wed, thu = (date(2026, 11, n) for n in (20, 23, 24, 25, 26))
        executor = MigrationExecutor(connection)
        latest = executor.loader.graph.leaf_nodes()
        target = [("portfolio", "0004_product_rules_and_settlement_dependencies")]
        executor.migrate(target)
        self.addCleanup(lambda: MigrationExecutor(connection).migrate(latest))
        historical = executor.loader.project_state(target).apps
        old_prices = historical.get_model("portfolio", "AssetPrice").objects
        old_rates = historical.get_model("portfolio", "FxRate").objects
        old = executor.loader.project_state(target).apps.get_model("portfolio", "DailySnapshot")
        usd = Asset.objects.create(code="USD", currency="USD")
        cny = Asset.objects.create(code="CNY")
        for day, nav in ((mon, 10), (tue, 11), (wed, 12), (thu, 13)):
            old_prices.create(asset_id=cny.pk, kind="nav", price=nav, date=day)
        for day in (tue, thu):
            old_prices.create(asset_id=usd.pk, kind="nav", price=10, date=day)
        old_rates.create(base="USD", quote="CNY", rate=7, date=thu)
        owners = {}
        for book in ("same", "between", "edited", "deleted", "first"):
            user = User.objects.create_user(book, email=f"{book}@example.test")
            owners[book] = user
            src = historical.get_model("channels", "UserChannel").objects.create(
                user_id=user.pk, name="原渠道"
            )
            asset, fx = (usd, 7) if book == "same" else (cny, 1)
            order = dict(user=user, asset=asset, status="confirmed", venue="otc", fx_rate=fx)
            Transaction.objects.create(
                **order, channel_id=src.pk, type="buy", trade_date=fri, amount=1000, shares=100
            )
            if book != "first":
                dest = historical.get_model("channels", "UserChannel").objects.create(
                    user_id=user.pk, name="新渠道"
                )
                transfer = dict(
                    **order,
                    amount=100,
                    trade_date=thu if book == "same" else wed,
                    transfer_group=uuid4(),
                )
                Transaction.objects.create(
                    **transfer, channel_id=src.pk, type="transfer_out", shares=-10
                )
                Transaction.objects.create(
                    **transfer, channel_id=dest.pk, type="transfer_in", shares=10
                )
            fields = dict(user_id=user.pk, realized_gain=0, in_transit=0, net_inflow=0)
            if book == "same":
                old.objects.create(
                    **fields,
                    date=tue,
                    total_market_value=0,
                    remaining_cost=0,
                    holding_gain=0,
                    missing_fx=1,
                    daily_gain_reason="当日缺汇率，涨跌无法计算",
                )
                old.objects.create(
                    **fields,
                    date=thu,
                    total_market_value=7000,
                    remaining_cost=7000,
                    holding_gain=0,
                    daily_gain_reason="当日发生转移，涨跌不计算",
                )
            else:
                if book != "first":
                    old.objects.create(
                        **fields,
                        date=mon,
                        total_market_value=1000,
                        remaining_cost=1000,
                        holding_gain=0,
                        daily_gain_reason="缺少前一日快照",
                    )
                reason = "缺少前一日快照" if book == "first" else "两次快照间发生转移，涨跌不计算"
                old.objects.create(
                    **fields,
                    date=thu,
                    total_market_value=1300,
                    remaining_cost=1000,
                    holding_gain=300,
                    daily_gain_reason=reason,
                )
        MigrationExecutor(connection).migrate(latest)
        return owners

    def test_upgrade_keeps_or_reassigns_provable_null_reasons(self) -> None:
        """A same-day transfer stays excluded; a split interval only includes later events."""
        tue, wed, thu = (date(2026, 11, d) for d in (24, 25, 26))
        books = self.upgrade_null_return_books()

        def result(book: str, day: date) -> tuple[Decimal | None, str]:
            snap = DailySnapshot.objects.get(user=books[book], date=day)
            return snap.daily_gain, snap.daily_gain_reason

        # The original summary proves a same-day transfer even if later transaction edits
        # prevent replaying the historical units. Its old valuation stays frozen.
        edited_leg = Transaction.objects.get(user=books["same"], type="transfer_out")
        edited_leg.notes = "后补备注"
        edited_leg.save()
        store_quotes(rates=[FxRate(base="USD", quote="CNY", date=tue, rate=7)])
        self.assertEqual(result("same", thu), (None, "当日发生转移，涨跌不计算"))
        settle_day(books["same"], wed)
        self.assertEqual(result("same", thu), (None, "当日发生转移，涨跌不计算"))

        settle_day(books["between"], tue)
        self.assertEqual(result("between", thu), (None, "两次快照间发生转移，涨跌不计算"))
        settle_day(books["between"], wed)
        self.assertEqual(result("between", wed), (None, "当日发生转移，涨跌不计算"))
        self.assertEqual(result("between", thu), (100, ""))

        # No original daily cash breakdown is needed when the original ledger and dated
        # movements reconcile, including when an old first snapshot gains a predecessor.
        settle_day(books["first"], wed)
        self.assertEqual(result("first", thu), (100, ""))

        # An interval reason alone cannot locate a transfer relative to a new boundary.
        edited_leg = Transaction.objects.get(user=books["edited"], type="transfer_out")
        edited_leg.notes = "后补备注"
        edited_leg.save()
        settle_day(books["edited"], wed)
        self.assertEqual(result("edited", thu), (None, "旧快照缺少逐日资金记录，请重算区间"))
        # Deleting both legs preserves the combined holdings and market value; the
        # original exclusion still prevents guessing that no transfer ever occurred.
        Transaction.objects.filter(
            user=books["deleted"], type__in=("transfer_in", "transfer_out")
        ).delete()
        settle_day(books["deleted"], wed)
        self.assertEqual(result("deleted", thu), (None, "旧快照缺少逐日资金记录，请重算区间"))

    def test_upgrade_partitions_only_reconciled_original_adjustments(self) -> None:
        """Changing, deleting or backfilling a dividend cannot manufacture its old date."""
        fri, mon, tue, wed = (date(2026, 11, d) for d in (20, 23, 24, 25))
        executor = MigrationExecutor(connection)
        latest = executor.loader.graph.leaf_nodes()
        target = [("portfolio", "0004_product_rules_and_settlement_dependencies")]
        executor.migrate(target)
        self.addCleanup(lambda: MigrationExecutor(connection).migrate(latest))
        historical = executor.loader.project_state(target).apps
        old_prices = historical.get_model("portfolio", "AssetPrice").objects
        old = executor.loader.project_state(target).apps.get_model("portfolio", "DailySnapshot")
        asset = Asset.objects.create(code="EVIDENCE")
        for day, price in ((fri, 10), (mon, 11), (tue, 12)):
            old_prices.create(asset_id=asset.pk, date=day, kind="nav", price=price)
        cases = {}
        for name in ("moved", "amount", "deleted", "replaced", "added", "left", "right", "after"):
            user = User.objects.create_user(name, email=f"{name}@example.test")
            channel = historical.get_model("channels", "UserChannel").objects.create(
                user_id=user.pk, name="旧渠道"
            )
            order = dict(
                user=user, channel_id=channel.pk, asset=asset, venue="otc", status="confirmed"
            )
            Transaction.objects.create(**order, type="buy", trade_date=fri, amount=1000, shares=100)
            entry = mon if name in ("moved", "left") else tue
            div = Transaction.objects.create(
                **order, type="cash_dividend", trade_date=entry, amount=30, shares=0
            )
            fields = dict(user_id=user.pk, remaining_cost=1000, in_transit=0)
            old.objects.create(
                **fields,
                date=fri,
                total_market_value=1000,
                holding_gain=0,
                realized_gain=0,
                net_inflow=1000,
            )
            old.objects.create(
                **fields,
                date=tue,
                total_market_value=1200,
                holding_gain=200,
                realized_gain=30,
                net_inflow=0,
                daily_gain=230,
            )
            if name == "moved":
                div.trade_date = wed
                div.save()
            elif name == "amount":
                div.amount = Decimal(75)
                div.save()
            elif name in ("deleted", "replaced"):
                historical.get_model("portfolio", "Transaction").objects.filter(pk=div.pk).delete()
            if name in ("replaced", "added"):
                Transaction.objects.create(
                    **order,
                    type="cash_dividend",
                    trade_date=tue,
                    amount=30 if name == "replaced" else 75,
                    shares=0,
                )
            cases[name] = (user, div)
        MigrationExecutor(connection).migrate(latest)
        after = cases["after"][1]
        after.trade_date = wed
        after.save()
        for name, (user, _) in cases.items():
            with self.subTest(name=name):
                settle_day(user, mon)
                snap = DailySnapshot.objects.get(user=user, date=tue)
                self.assertEqual(snap.total_market_value, 1200)
                if name in ("moved", "amount", "deleted", "replaced"):
                    self.assertIsNone(snap.daily_gain)
                    self.assertIn("重算区间", snap.daily_gain_reason)
                else:
                    self.assertEqual(snap.daily_gain, 100 if name == "left" else 130)
                settle_day(user, tue, force=True)
                snap.refresh_from_db()
                actual = {
                    "moved": 100,
                    "amount": 175,
                    "deleted": 100,
                    "replaced": 130,
                    "added": 205,
                    "left": 100,
                    "right": 130,
                    "after": 100,
                }
                self.assertEqual(snap.daily_gain, actual[name])

    def test_upgrade_zero_adjustment_with_offsetting_events(self) -> None:
        """A net zero adjustment may contain opposite cash movements on different days."""
        fri, mon, tue, wed = (date(2026, 11, d) for d in (20, 23, 24, 25))
        executor = MigrationExecutor(connection)
        latest = executor.loader.graph.leaf_nodes()
        target = [("portfolio", "0004_product_rules_and_settlement_dependencies")]
        executor.migrate(target)
        self.addCleanup(lambda: MigrationExecutor(connection).migrate(latest))
        historical = executor.loader.project_state(target).apps
        old_prices = historical.get_model("portfolio", "AssetPrice").objects
        old = executor.loader.project_state(target).apps.get_model("portfolio", "DailySnapshot")
        asset = Asset.objects.create(code="OFFSET")
        for day, price in ((fri, 10), (mon, 11), (tue, 12), (wed, 12)):
            old_prices.create(asset_id=asset.pk, date=day, kind="nav", price=price)
        owners = []
        for missing, additional_buy in ((False, False), (True, False), (False, True), (True, True)):
            name = f"offset-{missing}-{additional_buy}"
            user = User.objects.create_user(name, email=f"{name}@example.test")
            owners.append((user, missing, additional_buy))
            channel = historical.get_model("channels", "UserChannel").objects.create(
                user_id=user.pk, name="账户"
            )
            order = dict(
                user=user, channel_id=channel.pk, asset=asset, venue="otc", status="confirmed"
            )
            Transaction.objects.create(**order, type="buy", trade_date=fri, amount=1000, shares=100)
            if additional_buy:
                Transaction.objects.create(
                    **order, type="buy", trade_date=mon, amount=110, shares=10
                )
            dividend = Transaction.objects.create(
                **order, type="cash_dividend", trade_date=mon, amount=30, shares=0
            )
            purchase = Transaction.objects.create(
                **order, type="buy", trade_date=tue, amount=30, shares=Decimal("2.5")
            )
            old.objects.create(
                user_id=user.pk,
                date=fri,
                total_market_value=1000,
                remaining_cost=1000,
                holding_gain=0,
                realized_gain=0,
                in_transit=0,
                net_inflow=1000,
            )
            old.objects.create(
                user_id=user.pk,
                date=wed,
                total_market_value=1350 if additional_buy else 1230,
                remaining_cost=1140 if additional_buy else 1030,
                holding_gain=210 if additional_buy else 200,
                realized_gain=30,
                in_transit=0,
                net_inflow=0,
                daily_gain=240 if additional_buy else 230,
            )
            if missing:
                historical.get_model("portfolio", "Transaction").objects.filter(
                    pk__in=[dividend.pk, purchase.pk]
                ).delete()
        MigrationExecutor(connection).migrate(latest)
        for user, missing, additional_buy in owners:
            with self.subTest(missing=missing, additional_buy=additional_buy):
                settle_day(user, mon)
                snap = DailySnapshot.objects.get(user=user, date=wed)
                self.assertEqual(snap.total_market_value, 1350 if additional_buy else 1230)
                if missing:
                    self.assertIsNone(snap.daily_gain)
                    self.assertIn("重算区间", snap.daily_gain_reason)
                else:
                    self.assertEqual(snap.daily_gain, 110 if additional_buy else 100)
                settle_day(user, wed, force=True)
                snap.refresh_from_db()
                self.assertEqual(snap.daily_gain, 110 if additional_buy else 100)

    def test_upgrade_reconciles_original_receipt_and_snapshot_totals(self) -> None:
        """Validate both original endpoints even when the surviving sale explains the cash total."""
        fri, mon, tue = (date(2026, 11, d) for d in (20, 23, 24))
        executor = MigrationExecutor(connection)
        latest = executor.loader.graph.leaf_nodes()
        target = [("portfolio", "0004_product_rules_and_settlement_dependencies")]
        executor.migrate(target)
        self.addCleanup(lambda: MigrationExecutor(connection).migrate(latest))
        historical = executor.loader.project_state(target).apps
        old_prices = historical.get_model("portfolio", "AssetPrice").objects
        old = executor.loader.project_state(target).apps.get_model("portfolio", "DailySnapshot")
        asset = Asset.objects.create(code="RECEIPT")
        for day, price in ((fri, 10), (mon, 12), (tue, 13)):
            old_prices.create(asset_id=asset.pk, date=day, kind="nav", price=price)
        owners = []
        for changed in (
            "intact",
            "base_cost",
            "remaining_cost",
            "realized_gain",
            "holding_gain",
            "in_transit",
            "net_inflow",
            "total_market_value",
        ):
            user = User.objects.create_user(changed, email=f"{changed}@example.test")
            owners.append((user, changed))
            channel = historical.get_model("channels", "UserChannel").objects.create(
                user_id=user.pk, name="账户"
            )
            order = dict(user=user, channel_id=channel.pk, asset=asset, venue="otc")
            Transaction.objects.create(
                **order, type="buy", trade_date=fri, amount=1000, shares=100, status="confirmed"
            )
            sale = Transaction.objects.create(
                **order,
                type="sell",
                trade_date=mon,
                amount=None,
                shares=40,
                status="pending",
                fee=None,
            )
            historical.get_model("portfolio", "RedemptionReceipt").objects.create(
                transaction_id=sale.pk,
                client_request_id=uuid4(),
                confirm_date=mon,
                shares=20,
                nav=12,
                amount=240,
                fx_rate=1,
                fee=None,
                net_proceeds=240,
                remainder="defer",
            )
            old.objects.create(
                user_id=user.pk,
                date=fri,
                total_market_value=1000,
                remaining_cost=1001 if changed == "base_cost" else 1000,
                holding_gain=0,
                realized_gain=0,
                in_transit=0,
                net_inflow=1000,
            )
            accounts = dict(
                total_market_value=1040,
                remaining_cost=800,
                holding_gain=240,
                realized_gain=40,
                in_transit=0,
                net_inflow=0,
            )
            if changed in accounts:
                accounts[changed] += 1
            gain = accounts["total_market_value"] + accounts["in_transit"] - 1000 + 240
            old.objects.create(user_id=user.pk, date=tue, **accounts, daily_gain=gain)
        MigrationExecutor(connection).migrate(latest)
        for user, changed in owners:
            with self.subTest(changed=changed):
                settle_day(user, mon)
                snap = DailySnapshot.objects.get(user=user, date=tue)
                if changed == "intact":
                    self.assertEqual((snap.total_market_value, snap.daily_gain), (1040, 80))
                else:
                    self.assertIsNone(snap.daily_gain)
                    self.assertIn("重算区间", snap.daily_gain_reason)
