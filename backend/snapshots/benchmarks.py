"""Opt-in PostgreSQL benchmark. Run with make benchmark in a local development setup."""

import hashlib
import json
from datetime import date, timedelta
from decimal import Decimal
from statistics import median
from time import perf_counter
from typing import Any

from django.contrib.auth.models import User
from django.db import connection
from django.test import TransactionTestCase

from channels.models import UserChannel
from market_data.models import Asset, AssetPrice, FxRate
from market_data.services.quotes import store_quotes
from snapshots.models import DailySnapshot
from snapshots.settlement import range_transaction, recalculate_days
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
        self.measure(30, 1000, 10, correct=True)

    def test_year(self) -> None:
        """Maximum manual range."""
        self.measure(365, 100, 5)

    def measure(self, length: int, count: int, size: int, *, correct: bool = False) -> None:
        """Warm up by creating snapshots, then time three range replays."""
        days = [date(2025, 1, 1) + timedelta(days=i) for i in range(length)]
        user = User.objects.create_user("benchmark", email="benchmark@example.test")
        channel = UserChannel.objects.create(user=user, name="Bank")
        assets = [
            Asset.objects.create(code=f"B{i:04}", type="index", currency="CNY" if i else "USD")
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
                    fx_rate=1 if i % size else 7,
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
            rates=(FxRate(base="USD", quote="CNY", date=d, rate=7) for d in days),
        )
        with range_transaction(user):
            self.assertEqual(recalculate_days(user, days)["recalculated"], days)
        expected = self.digest()
        times = []
        queries = 0

        def record(execute: Any, *args: Any) -> Any:
            nonlocal queries
            queries += 1
            return execute(*args)

        digests = {10: expected}
        for run in range(3):
            shares = 10
            if correct:
                shares = 11 if run % 2 == 0 else 10
                Transaction.objects.filter(pk=orders[0].pk).update(shares=shares)
            queries = 0
            start = perf_counter()
            with connection.execute_wrapper(record), range_transaction(user):
                result = recalculate_days(user, days)
            times.append(round(perf_counter() - start, 4))
            self.assertEqual(result["recalculated"], days)
            actual = self.digest()
            self.assertEqual(actual, digests.setdefault(shares, actual))
        if correct:
            self.assertNotEqual(digests[10], digests[11])
        print(
            f"\n{length}d {count} trades {size} assets: {times} median={median(times)}s "
            f"sql={queries} corrected={correct} digest={actual}",
            flush=True,
        )

    def digest(self) -> str:
        """Compare all daily financial fields and frozen inputs without database metadata."""
        rows = [dict(row) for row in DailySnapshot.objects.order_by("date").values()]
        for row in rows:
            for key in ("id", "user_id", "created_at", "updated_at"):
                del row[key]
        return hashlib.sha256(json.dumps(rows, sort_keys=True, default=str).encode()).hexdigest()
