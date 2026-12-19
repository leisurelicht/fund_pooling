"""Authenticated API benchmarks on synthetic data. Run separately with make benchmark-api."""

import hashlib
from datetime import datetime, timedelta
from decimal import Decimal
from statistics import median
from time import perf_counter
from typing import Any
from unittest.mock import patch

from django.contrib.auth.models import User
from django.db import connection
from django.test import TransactionTestCase

from channels.models import UserChannel
from core.tests.clients import open_page
from market_data.calendar import SHANGHAI
from market_data.models import Asset, AssetPrice, FxRate
from market_data.services.quotes import store_quotes
from snapshots.models import DailySnapshot
from transactions.models import Transaction
from transactions.tests.factories import create_entry

NOW = datetime(2026, 11, 25, 15, tzinfo=SHANGHAI)
DAY = NOW.date()
POSITIONS = "/api/portfolio/positions/?ordering=-market_value&include_zero=0&page=1"
PRICES = "/api/market-data/assets/P000/prices/?kind=nav&to=2026-11-25"
REQUESTS = {
    "summary": "/api/portfolio/summary/",
    "asset": POSITIONS + "&group=asset&page_size=20",
    "channel": POSITIONS + "&group=channel&page_size=1",
    "detail": "/api/portfolio/assets/P000/",
    "chart-month": PRICES + "&from=2026-10-25",
    "chart-all": PRICES + "&from=0001-01-01",
    "performance-month": "/api/analytics/performance/?range=month",
    "performance-year": "/api/analytics/performance/?range=year",
    "performance-all": "/api/analytics/performance/?range=all",
}


class PortfolioBenchmark(TransactionTestCase):
    """Include session authentication, account checks, ORM reads, calculation and JSON rendering."""

    reset_sequences = True

    def test_small(self) -> None:
        """One year of history."""
        self.measure(100, 5, 365)

    def test_large(self) -> None:
        """Three years of history, with half the orders on one asset."""
        self.measure(1000, 20, 1095)

    def test_mixed(self) -> None:
        """Three years with completed redemptions in the ledger and the recent ten."""
        self.measure(1000, 20, 1095, mixed=True)

    def measure(self, count: int, size: int, days: int, *, mixed: bool = False) -> None:
        """Warm each route, then verify and time seven reads in alternating order."""
        self.enterContext(patch("django.utils.timezone.now", new=lambda: NOW))
        user = User.objects.create_user("reader", email="reader@example.test")
        open_page(self.client, user)
        self.seed(user, count, size, days, mixed=mixed)
        expected = {}
        for name, path in REQUESTS.items():
            response = self.client.get(path)
            self.assertEqual(response.status_code, 200)
            expected[name] = response.content
        samples: dict[str, list[float]] = {name: [] for name in REQUESTS}
        counts: dict[str, int] = {}
        queries = 0

        def record(execute: Any, *args: Any) -> Any:
            nonlocal queries
            queries += 1
            return execute(*args)

        for i in range(7):
            for name in REQUESTS if i % 2 else reversed(REQUESTS):
                queries = 0
                with connection.execute_wrapper(record):
                    start = perf_counter()
                    response = self.client.get(REQUESTS[name])
                    samples[name].append((perf_counter() - start) * 1000)
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.content, expected[name])
                self.assertEqual(queries, counts.setdefault(name, queries))
        label = "mixed" if mixed else "buys"
        for name, times in samples.items():
            print(
                f"{count} {label} {name}: {median(times):.2f}ms sql={counts[name]} "
                f"digest={hashlib.sha256(expected[name]).hexdigest()}",
                flush=True,
            )

    def seed(self, user: User, count: int, size: int, days: int, *, mixed: bool) -> None:
        """Generate a repeatable read workload with multiple channels, FX and missing days."""
        channels = [UserChannel.objects.create(user=user, name=f"渠道{i}") for i in range(3)]
        assets = [
            Asset.objects.create(
                code=f"P{i:03}", name=f"基金{i}", type="index", currency="CNY" if i else "USD"
            )
            for i in range(size)
        ]
        orders = []
        for i in reversed(range(count)):
            asset = assets[0 if i % 2 else 1 + i // 2 % (size - 1)]
            day = DAY - timedelta(days=i * days // count)
            if mixed and i < count // 2 and i % 5 == 1:
                create_entry(
                    user=user,
                    asset=asset,
                    channel=channels[i % 3],
                    type="sell",
                    venue="otc",
                    status="confirmed",
                    trade_date=day,
                    amount=11,
                    shares=1,
                    fx_rate=7 if asset == assets[0] else 1,
                )
                continue
            orders.append(
                Transaction(
                    user=user,
                    asset=asset,
                    channel=channels[i % 3],
                    type="buy",
                    venue="otc",
                    status="confirmed",
                    trade_date=day,
                    confirm_date=day,
                    amount=100,
                    confirmed_amount=100,
                    shares=10,
                    fx_rate=7 if asset == assets[0] else 1,
                )
            )
        Transaction.objects.bulk_create(orders)
        store_quotes(
            prices=[
                AssetPrice(
                    asset=assets[0],
                    date=DAY - timedelta(days=i),
                    kind="nav",
                    price=Decimal("10.25") + Decimal(i % 40) / 100,
                )
                for i in range(days)
            ]
            + [AssetPrice(asset=a, date=DAY, kind="nav", price=11) for a in assets[1:]],
            rates=[FxRate(base="USD", quote="CNY", date=DAY, rate=7)],
        )
        DailySnapshot.objects.bulk_create(
            [
                DailySnapshot(
                    user=user,
                    date=DAY - timedelta(days=i),
                    total_market_value=1000,
                    remaining_cost=900,
                    holding_gain=Decimal(i) / 100,
                    realized_gain=-10,
                    in_transit=0,
                    net_inflow=0,
                    daily_gain=Decimal("-0.01"),
                    missing_price=int(i % 71 == 0),
                )
                for i in range(1, days + 1)
                if i % 113
            ]
        )
