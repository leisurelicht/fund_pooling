"""产品历史规则、快照依赖与旧账本升级回归。"""

from datetime import date, time
from decimal import Decimal
from uuid import uuid4

from django.contrib.auth.models import User
from django.db import IntegrityError, connection, transaction
from django.db.migrations.executor import MigrationExecutor
from django.test import TestCase, TransactionTestCase
from django.urls import reverse

from portfolio.models import (
    Asset,
    AssetRule,
    DailySnapshot,
    DependencyScope,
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
        channel = old.get_model("portfolio", "Channel").objects.create(user_id=user.pk, name="银行")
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
        self.assertEqual(RedemptionReceipt.objects.values().get(), before_receipt)
        self.assertEqual(DailySnapshot.objects.values().get(), before_snapshot)
        self.assertFalse(SnapshotFxDependency.objects.exists())
        self.assertFalse(AssetRule.objects.exists())
