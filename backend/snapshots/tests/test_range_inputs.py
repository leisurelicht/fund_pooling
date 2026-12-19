"""Verify that sharing rows across closes never shares a future accounting effect."""

from datetime import date, timedelta
from decimal import Decimal
from unittest.mock import patch
from uuid import uuid4

from django.contrib.auth.models import User
from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from channels.models import UserChannel
from market_data.models import Asset, AssetPrice, AssetRule, FxRate
from market_data.services.quotes import store_quotes
from snapshots.models import (
    DailySnapshot,
    SnapshotFxDependency,
    SnapshotPriceDependency,
    SnapshotQuoteUse,
)
from snapshots.settlement import RangeInputs, recalculate_days, settle_day
from transactions.domain.balances import replay_balances
from transactions.domain.ledger import load_ledger, replay_interval
from transactions.models import RedemptionReceipt, Transaction


class RangeInputsTests(TestCase):
    """Use independently settled days as the reference for batch reads."""

    def setUp(self) -> None:
        """A subscription and a partially filled sale with backdated platform events."""
        self.user = User.objects.create_user("batch", email="batch@example.test")
        self.channel = UserChannel.objects.create(user=self.user, name="银行")
        self.asset = Asset.objects.create(code="BATCH", type="index", currency="USD")
        self.days = [date(2025, 3, 3) + timedelta(days=i) for i in range(8)]
        Transaction.objects.create(
            user=self.user,
            channel=self.channel,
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
            channel=self.channel,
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
            channel=self.channel,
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
        self.check_interval(self.days)

    def check_interval(self, days: list[date]) -> None:
        """Compare every unrounded channel pool and the dated effects against full replay."""
        inputs = RangeInputs.load(self.user, days)
        settlements = []
        flows: dict[date, Decimal] = {}
        for day in days:
            expected = load_ledger(self.user, day)
            with self.subTest(day=day), self.assertNumQueries(0):
                ledger = inputs.advance(day)
                settlements.extend(ledger.settlements)
                self.assertEqual(settlements, expected.settlements)
                self.assertTrue(flows.keys().isdisjoint(ledger.investor_flows))
                flows.update(ledger.investor_flows)
                self.assertEqual(flows, expected.investor_flows)
                self.assertEqual(ledger.cash_dividend, expected.cash_dividend)
                self.assertEqual(ledger.transfer_fee, expected.transfer_fee)
                self.assertEqual(ledger.has_transfer, expected.has_transfer)
                self.assertEqual(ledger.in_transit, expected.in_transit)
                self.assertEqual(ledger.net_inflow, expected.net_inflow)
                self.assertEqual(ledger.reserved_shares, expected.reserved_shares)
                self.assertEqual(inputs.balances, replay_balances(expected))

    def test_payments_refunds_and_batch_restart(self) -> None:
        """Cash crosses the first close and resolves independently of each later payment."""
        for status, paid, amount, terms in (
            ("confirmed", 0, 80, dict(confirm_date=self.days[3], confirmed_amount=70, shares=7)),
            ("failed", 1, 20, dict(failed_on=self.days[5], confirmed_amount=0)),
            ("pending", 3, 10, {}),
        ):
            Transaction.objects.create(
                user=self.user,
                asset=self.asset,
                channel=self.channel,
                type="buy",
                venue="otc",
                status=status,
                trade_date=self.days[paid],
                amount=amount,
                fx_rate=7,
                **terms,
            )
        self.check_interval(self.days)
        self.check_interval(self.days[2:5])
        self.check_interval(self.days[4:])
        result = recalculate_days(self.user, self.days)
        self.assertEqual(result["recalculated"], self.days)
        self.assertEqual(
            list(self.user.snapshots.order_by("date").values_list("in_transit", flat=True)),
            [560, 700, 700, 210, 210, 70, 70, 70],
        )

    def test_transfer_dividend_and_fractional_cost(self) -> None:
        """A transfer consumes the original pool only once even when its incoming leg is first."""
        other = UserChannel.objects.create(user=self.user, name="券商")
        group = uuid4()
        for kind, offset, channel, amount, shares, fee, pair in (
            ("transfer_in", 5, other, 12, 1, 0, group),
            ("transfer_out", 5, self.channel, 12, -1, 1, group),
            ("cash_dividend", 6, other, 2, 0, 0, None),
            ("opening_balance", 3, other, 31, 3, 0, None),
        ):
            Transaction.objects.create(
                user=self.user,
                asset=self.asset,
                channel=channel,
                type=kind,
                venue="otc",
                status="confirmed",
                trade_date=self.days[offset],
                amount=amount,
                shares=shares,
                fee=fee,
                transfer_group=pair,
                fx_rate=Decimal("7.123456"),
            )
        self.check_interval(self.days)
        self.check_interval(self.days[4:])
        self.check_interval(self.days[::2])
        for day in self.days:
            settle_day(self.user, day)
        expected = list(self.user.snapshots.values())
        self.assertEqual(recalculate_days(self.user, self.days)["skipped"], [])
        self.assertEqual(list(self.user.snapshots.values()), expected)

    def test_invalid_schedule(self) -> None:
        """Reusing cost pools requires strictly increasing dates."""
        for days in ([], self.days[::-1], self.days[:1] * 2):
            with self.subTest(days=days), self.assertRaises(ValueError):
                list(replay_interval([], days))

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
        self.assertFalse(
            [q["sql"] for q in queries if q["sql"].startswith(("INSERT", "UPDATE", "DELETE"))]
        )
        self.assertLessEqual(len(queries), 16)
        for model, count in (
            (SnapshotPriceDependency, 1),
            (SnapshotFxDependency, 1),
            (SnapshotQuoteUse, 1),
            (Transaction, 1),
            (RedemptionReceipt, 1),
            (AssetRule, 1),
            (AssetPrice, 2),
            (FxRate, 2),
        ):
            source = f'FROM "{model._meta.db_table}"'
            self.assertEqual(sum(source in q["sql"] for q in queries), count, source)

    def test_bulk_create_and_mixed_repair(self) -> None:
        """Fill missing dates alongside changed and unchanged closes, keeping stable IDs."""
        days = self.days[:4]
        store_quotes(
            prices=[AssetPrice(asset=self.asset, kind="nav", date=d, price=10) for d in days],
            rates=[FxRate(base="USD", quote="CNY", date=d, rate=7) for d in days],
        )
        with CaptureQueriesContext(connection) as queries:
            result = recalculate_days(self.user, days)
        self.assertEqual(result["recalculated"], days)
        inserts = [q for q in queries if q["sql"].startswith("INSERT")]
        self.assertEqual(len(inserts), 2)
        first, second, third, last = self.user.snapshots.order_by("date")
        second.delete()
        DailySnapshot.objects.filter(pk=third.pk).update(total_market_value=0)
        old_uses = list(first.quote_uses.values())
        # Repair an independent missing reference even when the valuation is unchanged.
        last.quote_uses.all().delete()
        with CaptureQueriesContext(connection) as queries:
            recalculate_days(self.user, days)
        self.assertEqual(sum(q["sql"].startswith("INSERT") for q in queries), 3)
        self.assertEqual(self.user.snapshots.count(), len(days))
        self.assertEqual(list(first.quote_uses.values()), old_uses)
        self.assertEqual(last.quote_uses.count(), 1)
        self.assertEqual(self.user.snapshots.get(pk=last.pk).updated_at, last.updated_at)
        fixed = self.user.snapshots.get(pk=third.pk)
        self.assertEqual(fixed.total_market_value, 630)
        self.assertEqual(fixed.created_at, third.created_at)
        self.assertGreater(fixed.updated_at, third.updated_at)
        self.assertEqual(SnapshotQuoteUse.objects.count(), len(days))

    def test_gap_changes_preserve_unrelated_dependencies(self) -> None:
        """Switch one asset's coverage without replacing the other asset's quote uses."""
        days = self.days[:4]
        other = Asset.objects.create(code="PRICED", type="index")
        store_quotes(prices=[AssetPrice(asset=other, kind="close", date=d, price=10) for d in days])
        Transaction.objects.create(
            user=self.user,
            asset=other,
            channel=self.channel,
            type="buy",
            venue="exchange",
            status="confirmed",
            trade_date=days[0],
            shares=9,
            amount=90,
        )
        recalculate_days(self.user, days)
        uses = list(SnapshotQuoteUse.objects.filter(asset=other).order_by("pk").values())
        self.assertEqual(len(uses), len(days))
        self.assertTrue(SnapshotPriceDependency.objects.exists())
        self.assertTrue(SnapshotFxDependency.objects.exists())
        Transaction.objects.filter(asset=self.asset, type="buy").update(status="voided")
        recalculate_days(self.user, days)
        self.assertFalse(SnapshotPriceDependency.objects.exists())
        self.assertFalse(SnapshotFxDependency.objects.exists())
        self.assertEqual(list(SnapshotQuoteUse.objects.order_by("pk").values()), uses)

    def test_late_link_failure_rolls_back_the_entire_batch(self) -> None:
        """Never leave new snapshots or price dependencies behind on unexpected failure."""
        with (
            patch.object(
                SnapshotFxDependency.objects, "bulk_create", side_effect=RuntimeError("stop")
            ),
            self.assertRaisesRegex(RuntimeError, "stop"),
        ):
            recalculate_days(self.user, self.days, ensure_previous=True)
        self.assertFalse(self.user.snapshots.exists())
        self.assertFalse(SnapshotPriceDependency.objects.exists())
        self.assertFalse(SnapshotFxDependency.objects.exists())
