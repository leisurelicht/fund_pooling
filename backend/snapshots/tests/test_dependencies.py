"""快照行情依赖约束。"""

from datetime import date

from django.contrib.auth.models import User
from django.db import IntegrityError, transaction
from django.test import TestCase

from market_data.models import Asset
from snapshots.models import (
    DailySnapshot,
    DependencyScope,
    SnapshotFxDependency,
    SnapshotPriceDependency,
)


class DependencyTests(TestCase):
    """独立维护当日与前序估值依赖。"""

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
