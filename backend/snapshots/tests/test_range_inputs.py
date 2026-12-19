"""Verify that sharing rows across closes never shares a future accounting effect."""

from datetime import date, timedelta
from uuid import uuid4

from django.contrib.auth.models import User
from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from channels.models import UserChannel
from market_data.models import Asset, AssetPrice, AssetRule, FxRate
from market_data.services.quotes import store_quotes
from snapshots.models import DailySnapshot, SnapshotFxDependency, SnapshotPriceDependency
from snapshots.settlement import RangeInputs, recalculate_days, settle_day
from transactions.domain.ledger import load_ledger, replay_ledger
from transactions.models import RedemptionReceipt, Transaction


class RangeInputsTests(TestCase):
    """Use independently settled days as the reference for batch reads."""

    def setUp(self) -> None:
        """A subscription and a partially filled sale with backdated platform events."""
        self.user = User.objects.create_user("batch", email="batch@example.test")
        channel = UserChannel.objects.create(user=self.user, name="银行")
        self.asset = Asset.objects.create(code="BATCH", type="index", currency="USD")
        self.days = [date(2025, 3, 3) + timedelta(days=i) for i in range(8)]
        Transaction.objects.create(
            user=self.user,
            channel=channel,
            asset=self.asset,
            type="buy",
            venue="otc",
            status="confirmed",
            trade_date=self.days[1],
            confirm_date=self.days[0],
            amount=100,
            confirmed_amount=90,
            shares=9,
            fx_rate=7,
        )
        sale = Transaction.objects.create(
            user=self.user,
            channel=channel,
            asset=self.asset,
            type="sell",
            venue="otc",
            status="pending",
            trade_date=self.days[4],
            effective_application_date=self.days[2],
            shares=5,
            amount=24,
            net_proceeds=24,
            fee=0,
            nav=12,
        )
        RedemptionReceipt.objects.create(
            transaction=sale,
            client_request_id=uuid4(),
            result_version=timezone.now(),
            confirm_date=self.days[4],
            shares=2,
            nav=12,
            amount=24,
            net_proceeds=24,
            fee=0,
            fx_rate=7,
            remainder="defer",
        )
        Transaction.objects.create(
            user=self.user,
            channel=channel,
            asset=self.asset,
            type="buy",
            venue="exchange",
            status="confirmed",
            trade_date=self.days[-1],
            amount=12,
            shares=1,
            fx_rate=8,
        )

    def test_backdated_orders_and_receipts(self) -> None:
        """No additional queries, including at the partial fill and reservation boundary."""
        inputs = RangeInputs.load(self.user, self.days[0], self.days[-1])
        for day in self.days:
            expected = load_ledger(self.user, day)
            with self.subTest(day=day), self.assertNumQueries(0):
                self.assertEqual(replay_ledger(inputs.orders, day), expected)

    def test_daily_results_and_bounded_reads(self) -> None:
        """Carry previous quotes, expire them, then recover without looking ahead."""
        first, last = self.days[0], self.days[-1]
        prior = first - timedelta(days=3)
        AssetRule.objects.create(
            asset=self.asset, effective_from=self.days[4], announcement="延迟", nav_lag_days=1
        )
        store_quotes(
            prices=[
                AssetPrice(asset=self.asset, kind="nav", date=prior, price=10),
                AssetPrice(asset=self.asset, kind="nav", date=last, price=12),
                AssetPrice(asset=self.asset, kind="close", date=last, price=13),
            ],
            rates=[
                FxRate(base="USD", quote="CNY", date=prior, rate=7),
                FxRate(base="USD", quote="CNY", date=last, rate=8),
            ],
        )
        for day in self.days:
            settle_day(self.user, day)
        snapshots = DailySnapshot.objects.order_by("date")
        expected = list(snapshots.values())
        self.assertEqual(expected[0]["total_market_value"], 630)
        self.assertEqual(expected[2]["missing_price"], 1)
        self.assertEqual(expected[-1]["total_market_value"], (7 * 12 + 13) * 8)
        self.assertTrue(SnapshotPriceDependency.objects.exists())
        self.assertTrue(SnapshotFxDependency.objects.exists())
        with CaptureQueriesContext(connection) as queries:
            result = recalculate_days(self.user, self.days)
        self.assertEqual(result["recalculated"], self.days)
        self.assertEqual(list(snapshots.values()), expected)
        for model, count in (
            (Transaction, 1),
            (RedemptionReceipt, 1),
            (AssetRule, 1),
            (AssetPrice, 2),
            (FxRate, 2),
        ):
            source = f'FROM "{model._meta.db_table}"'
            self.assertEqual(sum(source in q["sql"] for q in queries), count, source)
