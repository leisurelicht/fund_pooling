"""Opt-in PostgreSQL benchmark. Run with make benchmark in a local development setup."""

import hashlib
import json
from collections import Counter
from datetime import date, timedelta
from decimal import Decimal
from statistics import median
from time import perf_counter
from typing import Any, Literal

from django.contrib.auth.models import User
from django.db import connection
from django.test import TransactionTestCase

from channels.models import UserChannel
from market_data.models import Asset, AssetPrice, FxRate
from market_data.services.quotes import store_quotes
from snapshots.models import (
    DailySnapshot,
    SnapshotFxDependency,
    SnapshotPriceDependency,
    SnapshotQuoteUse,
)
from snapshots.settlement import range_transaction, recalculate_days
from transactions.domain.balances import Balances, advance_balances
from transactions.domain.ledger import replay_interval
from transactions.domain.ledger_orders import load_orders
from transactions.models import Transaction


class SnapshotBenchmark(TransactionTestCase):
    """Measure a locked range replay including snapshot writes but excluding fixture setup."""

    def test_month(self) -> None:
        """One automatic batch on a small book."""
        self.measure(30, 100, 5)

    def test_busy_month(self) -> None:
        """One automatic batch with more history."""
        self.measure(30, 1000, 10)

    def test_busy_year(self) -> None:
        """A full year with enough history to expose repeated accounting work."""
        self.measure(365, 1000, 10)

    def test_corrected_month(self) -> None:
        """Change a historical purchase before every replay so valuations must be rewritten."""
        self.measure(30, 1000, 10, scenario="correct")

    def test_create_year(self) -> None:
        """Create all closes and their quote uses from an empty history."""
        self.measure(365, 1000, 10, scenario="create")

    def test_gap_month(self) -> None:
        """Move the book between priced and unpriced holdings, including missing FX."""
        self.measure(30, 1000, 10, scenario="gaps")

    def test_year(self) -> None:
        """Maximum manual range."""
        self.measure(365, 100, 5)

    def measure(
        self,
        length: int,
        count: int,
        size: int,
        *,
        scenario: Literal["repeat", "correct", "create", "gaps"] = "repeat",
    ) -> None:
        """Warm up by creating snapshots, then time three range replays."""
        days = [date(2025, 1, 1) + timedelta(days=i) for i in range(length)]
        user = User.objects.create_user("benchmark", email="benchmark@example.test")
        channel = UserChannel.objects.create(user=user, name="Bank")
        assets = [
            Asset.objects.create(
                code=f"B{i:04}", type="index", currency="CNY" if i or scenario == "gaps" else "USD"
            )
            for i in range(size)
        ]
        orders = Transaction.objects.bulk_create(
            [
                Transaction(
                    user=user,
                    asset=assets[i % size],
                    channel=channel,
                    type="buy",
                    venue="exchange",
                    status="confirmed",
                    amount=100,
                    shares=10,
                    fx_rate=1 if i % size or scenario == "gaps" else 7,
                    trade_date=days[-1] - timedelta(days=(count - i) * 1095 // count),
                )
                for i in range(count)
            ]
        )
        store_quotes(
            prices=(
                AssetPrice(asset=a, kind="close", date=d, price=10 + Decimal(i % 19) / 100)
                for i, d in enumerate(days)
                for a in assets
            ),
            rates=()
            if scenario == "gaps"
            else (FxRate(base="USD", quote="CNY", date=d, rate=7) for d in days),
        )
        if scenario == "gaps":
            unpriced = Asset.objects.create(code="GAP", type="index", currency="USD")
        with range_transaction(user):
            self.assertEqual(recalculate_days(user, days)["recalculated"], days)
        expected = self.digest()
        times = []
        counts = []
        queries: Counter[str] = Counter()

        def record(execute: Any, sql: str, *args: Any) -> Any:
            queries[sql.split(" ", 1)[0]] += 1
            return execute(sql, *args)

        digests = {False: expected}
        for run in range(3):
            change = scenario in ("correct", "gaps") and run % 2 == 0
            if scenario == "correct":
                Transaction.objects.filter(pk=orders[0].pk).update(shares=11 if change else 10)
            elif scenario == "create":
                user.snapshots.all().delete()
            elif scenario == "gaps":
                Transaction.objects.filter(pk=orders[0].pk).update(
                    asset=unpriced if change else assets[0], fx_rate=7 if change else 1
                )
            queries.clear()
            start = perf_counter()
            with connection.execute_wrapper(record), range_transaction(user):
                result = recalculate_days(user, days)
            times.append(round(perf_counter() - start, 4))
            counts.append(queries.total())
            self.assertEqual(result["recalculated"], days)
            actual = self.digest()
            self.assertEqual(actual, digests.setdefault(change, actual))
        if scenario in ("correct", "gaps"):
            self.assertNotEqual(digests[False], digests[True])
        # Profile the same postings separately from ORM loading, valuation and SQL.
        loaded = load_orders(user, days[-1])
        replay_times = []
        for _ in range(3):
            balances: Balances = {}
            start = perf_counter()
            for ledger in replay_interval(loaded, days):
                advance_balances(balances, ledger)
            replay_times.append(perf_counter() - start)
        print(
            f"\n{length}d {count} trades {size} assets: {times} median={median(times)}s "
            f"sql={counts} last={dict(queries)} {scenario} "
            f"replay={median(replay_times) * 1000:.2f}ms "
            f"digest={actual}",
            flush=True,
        )

    def digest(self) -> str:
        """Compare financial fields, frozen inputs and dependency sets without row IDs."""
        rows = [dict(row) for row in DailySnapshot.objects.order_by("date").values()]
        for row in rows:
            for key in ("id", "user_id", "created_at", "updated_at"):
                del row[key]
        links = [
            sorted(
                SnapshotQuoteUse.objects.values_list(
                    "snapshot__date", "date", "asset__code", "kind", "currency"
                )
            ),
            sorted(
                SnapshotPriceDependency.objects.values_list(
                    "snapshot__date", "date", "asset__code", "kind", "scope"
                )
            ),
            sorted(
                SnapshotFxDependency.objects.values_list(
                    "snapshot__date", "date", "base", "quote", "scope"
                )
            ),
        ]
        return hashlib.sha256(
            json.dumps([rows, links], sort_keys=True, default=str).encode()
        ).hexdigest()
