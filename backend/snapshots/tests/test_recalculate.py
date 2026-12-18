"""Explicit range settlement through the settings API, using real PostgreSQL snapshots."""

from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from io import StringIO
from typing import Any
from unittest.mock import patch
from uuid import uuid4

from django.contrib.auth.models import User
from django.core.management import CommandError, call_command
from django.db import connections, transaction
from django.test import TransactionTestCase
from django.urls import reverse
from rest_framework import status

from channels.models import UserChannel
from core.tests.clients import open_page
from market_data.calendar import SHANGHAI
from market_data.models import Asset, AssetPrice, FxRate
from market_data.services.quotes import store_quotes
from portfolio.domain.valuation import settlement_cutoff
from sips.models import SIPPlan
from snapshots import settlement
from snapshots.models import DailySnapshot
from snapshots.settlement import settle_day
from transactions.models import Transaction


class RecalculateTests(TransactionTestCase):
    """Exercise the range, owner, repair and replay boundaries together."""

    tue = date(2026, 11, 17)
    wed = date(2026, 11, 18)
    thu = date(2026, 11, 19)
    fri = date(2026, 11, 20)

    def setUp(self) -> None:
        """Authenticate a book with a real pending application."""
        self.user = User.objects.create_user("range", email="range@example.test")
        open_page(self.client, self.user)
        self.url = reverse("snapshots:recalculate")
        self.asset = Asset.objects.create(code="RANGE", type="index")
        self.channel = UserChannel.objects.create(user=self.user, name="银行")
        self.order = Transaction.objects.create(
            user=self.user,
            asset=self.asset,
            channel=self.channel,
            trade_date=self.tue,
            type="buy",
            venue="otc",
            status="pending",
            amount=500,
        )

    def recalculate(self, start: date, end: date) -> dict[str, Any]:
        """Submit an interval through the authenticated JSON endpoint."""
        response = self.client.post(
            self.url,
            {"from_date": str(start), "to_date": str(end)},
            content_type="application/json",
        )
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        return response.json()

    def confirm(self) -> None:
        """Record Wednesday's actual purchase confirmation after prior settlement."""
        self.order.status = Transaction.Status.CONFIRMED
        self.order.confirm_date = self.wed
        self.order.shares = Decimal(50)
        self.order.confirmed_amount = Decimal(500)
        self.order.save()

    def test_sip_confirmation_and_quote_repair(self) -> None:
        """Follow a scheduled purchase from the public plan API to a repaired daily return."""
        self.order.delete()
        plans = reverse("sips:plan-list")
        history = reverse("snapshots:list")
        registered = self.client.post(
            reverse("sips:create-requests"),
            {
                "asset_code": self.asset.code,
                "channel_id": self.channel.pk,
                "amount": "500.00",
                "frequency": "weekly",
                "deduction_day": self.tue.isoweekday(),
                "start_date": str(self.tue),
                "end_type": "by_count",
                "end_count": 1,
            },
            headers={"Idempotency-Key": str(uuid4())},
            content_type="application/json",
        )
        self.assertEqual(registered.status_code, status.HTTP_201_CREATED)
        call_command("generate_sip_orders", "--date", str(self.tue), stdout=StringIO())
        self.assertFalse(Transaction.objects.exists())
        created = self.client.post(
            plans, {"request_id": registered.json()["id"]}, content_type="application/json"
        )
        self.assertEqual(created.status_code, status.HTTP_201_CREATED)
        for _ in range(2):
            call_command("generate_sip_orders", "--date", str(self.tue), stdout=StringIO())
        order = Transaction.objects.get()
        self.assertEqual(order.sip_plan_id, created.json()["id"])
        self.assertEqual(
            (order.user, order.asset, order.channel), (self.user, self.asset, self.channel)
        )
        self.recalculate(self.tue, self.wed)
        self.assertEqual([s["in_transit"] for s in self.client.get(history).json()], ["500.00"] * 2)

        confirmed = self.client.post(
            reverse("transactions:confirm", args=[order.pk]),
            {"confirmed_amount": 500, "shares": 50, "nav": 10, "confirm_date": str(self.wed)},
            content_type="application/json",
        )
        self.assertEqual(confirmed.status_code, status.HTTP_200_OK)
        plan = self.client.get(plans).json()["results"][0]
        self.assertEqual((plan["status"], plan["confirmed_count"]), ("ended", 1))
        self.recalculate(self.tue, self.wed)
        self.assertEqual(self.client.get(history).json()[-1]["missing_price"], 1)
        store_quotes(prices=[AssetPrice(asset=self.asset, date=self.wed, kind="nav", price=11)])
        day = self.client.get(history).json()[-1]
        self.assertEqual((day["total_market_value"], day["daily_gain"]), ("550.00", "50.00"))
        self.assertEqual((day["in_transit"], day["missing_price"]), ("0.00", 0))

        open_page(self.client, User.objects.create_user("other", email="other@example.test"))
        self.assertEqual(self.client.get(plans).json()["results"], [])
        self.assertEqual(self.client.get(history).json(), [])

    def test_preview_before_automatic_debit_is_finalized_once(self) -> None:
        """A payment after an early preview belongs to that day, never tomorrow's gain."""
        self.order.delete()
        SIPPlan.objects.create(
            user=self.user,
            asset=self.asset,
            channel=self.channel,
            amount=500,
            start_date=self.tue,
            frequency="weekly",
            deduction_day=self.tue.isoweekday(),
        )
        morning = datetime.combine(self.tue, time(8), SHANGHAI)
        with patch("django.utils.timezone.now", return_value=morning):
            self.recalculate(self.tue - timedelta(days=1), self.tue)
            preview = DailySnapshot.objects.get(user=self.user, date=self.tue)
            self.assertTrue(preview.pending_close)
            self.assertEqual(preview.in_transit, 0)
        with patch("django.utils.timezone.now", return_value=morning + timedelta(hours=1)):
            call_command("generate_sip_orders", stdout=StringIO())
            self.assertEqual(Transaction.objects.get(user=self.user).amount, 500)
        for day in (self.tue, self.wed):
            with patch("django.utils.timezone.now", return_value=settlement_cutoff(day)):
                call_command("settle_snapshot", "--sync", stdout=StringIO())
                self.assertFalse(settle_day(self.user, day))
            snap = DailySnapshot.objects.get(user=self.user, date=day)
            self.assertFalse(snap.pending_close)
            self.assertEqual(snap.in_transit, 500)
            self.assertEqual(snap.daily_gain, 0)
            if day == self.tue:
                self.assertEqual(snap.pk, preview.pk)
                self.assertEqual(snap.net_inflow, 500)

    def test_preview_never_becomes_a_stale_return_base(self) -> None:
        """Use live returns before close and skip an unclosed base if the job ran late."""
        clock = datetime.combine(self.wed, time(9), SHANGHAI)
        with patch("django.utils.timezone.now", return_value=clock):
            self.recalculate(self.tue, self.wed)
            self.confirm()
            AssetPrice.objects.create(asset=self.asset, date=self.wed, kind="nav", price=11)
            summary = self.client.get(reverse("portfolio:summary")).json()
            self.assertEqual(summary["daily_gain"], "50.00")
        AssetPrice.objects.create(asset=self.asset, date=self.thu, kind="nav", price=12)
        with patch("django.utils.timezone.now", return_value=settlement_cutoff(self.thu)):
            settle_day(self.user, self.thu)
            thursday = DailySnapshot.objects.get(user=self.user, date=self.thu)
            self.assertEqual(thursday.daily_gain, 100)
            self.assertTrue(settle_day(self.user, self.wed))
            thursday.refresh_from_db()
            self.assertEqual(thursday.daily_gain, 50)

    def test_backfill_updates_next_close_across_a_missed_preview(self) -> None:
        """Both the preview and the next final close use the newly inserted base."""
        settle_day(self.user, self.tue)
        self.confirm()
        for day, price in [(self.wed, 11), (self.thu, 12), (self.fri, 13)]:
            AssetPrice.objects.create(asset=self.asset, date=day, kind="nav", price=price)
        with patch(
            "django.utils.timezone.now", return_value=datetime.combine(self.thu, time(9), SHANGHAI)
        ):
            settle_day(self.user, self.thu)
        with patch("django.utils.timezone.now", return_value=settlement_cutoff(self.fri)):
            settle_day(self.user, self.fri)
            self.assertTrue(settle_day(self.user, self.wed))
        rows = DailySnapshot.objects.filter(user=self.user, date__gte=self.thu).order_by("date")
        self.assertEqual(
            list(rows.values_list("pending_close", "daily_gain")), [(True, 50), (False, 100)]
        )

    def test_reject_future_snapshots_before_any_write(self) -> None:
        """Future dates cannot preempt the daily task, including at Shanghai midnight."""
        with patch("django.utils.timezone.now", return_value=settlement_cutoff(self.tue)):
            response = self.client.post(
                self.url,
                {"from_date": str(self.tue), "to_date": str(self.wed)},
                content_type="application/json",
            )
            self.assertEqual(response.status_code, 400)
            self.assertIn("to_date", response.json())
            with self.assertRaisesMessage(CommandError, "结算日期不能晚于今天"):
                call_command("settle_snapshot", "--date", str(self.wed), "--sync")
        self.assertFalse(DailySnapshot.objects.exists())

    def test_insert_rebases_only_the_successor_return_and_leaves_other_books_untouched(
        self,
    ) -> None:
        """An inserted Thursday replaces Wednesday as the basis for Friday's existing close."""
        for day, price in [(self.wed, 11), (self.thu, 12), (self.fri, 13)]:
            AssetPrice.objects.create(asset=self.asset, kind="nav", date=day, price=price)
        other = User.objects.create_user("other-range", email="other-range@example.test")
        for day in (self.tue, self.wed):
            settle_day(self.user, day)
            settle_day(other, day)
        self.confirm()
        settle_day(self.user, self.fri)
        settle_day(other, self.fri)
        frozen = DailySnapshot.objects.exclude(user=self.user, date__gte=self.wed).order_by("pk")
        outside = list(frozen.values())
        snapshots = DailySnapshot.objects.filter(user=self.user).order_by("date")
        successor = snapshots.get(date=self.fri)
        self.assertEqual(successor.daily_gain, 150)
        self.assertEqual(snapshots.get(date=self.wed).in_transit, 500)
        expected = {"recalculated": [str(self.wed), str(self.thu)], "skipped": [], "total": 2}
        self.assertEqual(self.recalculate(self.wed, self.thu), expected)
        actual = snapshots.filter(date__range=(self.wed, self.thu))
        self.assertEqual(
            list(actual.values_list("total_market_value", "in_transit", "daily_gain")),
            [(550, 0, 50), (600, 0, 50)],
        )
        saved = list(actual.values())
        successor.refresh_from_db()
        self.assertEqual((successor.total_market_value, successor.daily_gain), (650, 50))
        self.assertEqual(successor.daily_gain_pct, Decimal("8.3333"))
        timestamp = successor.updated_at
        self.assertEqual(self.recalculate(self.wed, self.thu), expected)
        successor.refresh_from_db()
        self.assertEqual(successor.updated_at, timestamp)
        self.assertEqual(list(actual.values()), saved)
        self.assertEqual(list(frozen.values()), outside)

    def test_missing_price_and_rate_are_settled_and_remain_repairable(self) -> None:
        """Missing quotes persist as a completed date with dependencies for automatic repair."""
        self.confirm()
        self.asset.currency = "USD"
        self.asset.save()
        self.order.fx_rate = Decimal(7)
        self.order.save()
        settle_day(self.user, self.tue)
        self.assertEqual(self.recalculate(self.wed, self.wed)["recalculated"], [str(self.wed)])
        snap = DailySnapshot.objects.get(user=self.user, date=self.wed)
        self.assertEqual((snap.daily_gain, snap.missing_price, snap.missing_fx), (None, 1, 1))
        self.assertIn("缺价格", snap.daily_gain_reason)
        store_quotes(prices=[AssetPrice(asset=self.asset, kind="nav", date=self.wed, price=11)])
        snap.refresh_from_db()
        self.assertEqual((snap.daily_gain, snap.missing_price, snap.missing_fx), (None, 0, 1))
        self.assertIn("缺汇率", snap.daily_gain_reason)
        store_quotes(rates=[FxRate(date=self.wed, base="USD", quote="CNY", rate=7)])
        snap.refresh_from_db()
        self.assertEqual((snap.total_market_value, snap.daily_gain), (3850, 350))

    def test_range_uses_one_version_across_concurrent_admin_edits(self) -> None:
        """Both the old confirmation and old Thursday price remain visible until the next run."""
        self.confirm()
        for day, price in [(self.wed, 11), (self.thu, 12)]:
            AssetPrice.objects.create(asset=self.asset, date=day, kind="nav", price=price)
        settle_day(self.user, self.tue)
        write = settlement._write_snapshot

        def edit() -> None:
            try:
                with transaction.atomic():
                    Transaction.objects.filter(pk=self.order.pk).update(shares=60)
                    AssetPrice.objects.filter(asset=self.asset, date=self.thu).update(price=13)
            finally:
                connections.close_all()

        def write_then_edit(
            user: User, day: date, previous: DailySnapshot | None, *, reprice_only: bool = False
        ) -> tuple[DailySnapshot, bool]:
            result = write(user, day, previous, reprice_only=reprice_only)
            if day == self.wed:
                with ThreadPoolExecutor(max_workers=1) as worker:
                    worker.submit(edit).result(timeout=5)
            return result

        values = DailySnapshot.objects.filter(user=self.user, date__gte=self.wed).order_by("date")
        with patch.object(settlement, "_write_snapshot", write_then_edit):
            self.assertEqual(self.recalculate(self.wed, self.thu)["skipped"], [])
        self.assertEqual(
            list(values.values_list("total_market_value", "daily_gain")), [(550, 50), (600, 50)]
        )
        self.assertEqual(self.recalculate(self.wed, self.thu)["skipped"], [])
        self.assertEqual(
            list(values.values_list("total_market_value", "daily_gain")), [(660, 160), (780, 120)]
        )

    def test_daily_overflow_keeps_the_previous_result_and_skips_dependent_dates(self) -> None:
        """Roll back an unrepresentable gain, then allow a corrected range to be retried."""
        for day in (self.tue, self.wed, self.thu):
            settle_day(self.user, day)
        self.confirm()
        self.order.shares = Decimal("1000000000000")
        self.order.save()
        price = AssetPrice.objects.create(asset=self.asset, kind="nav", date=self.wed, price=2)
        old = list(DailySnapshot.objects.filter(date__gte=self.wed).values())
        result = self.recalculate(self.tue, self.thu)
        self.assertEqual(result["recalculated"], [str(self.tue)])
        self.assertEqual([d["date"] for d in result["skipped"]], [str(self.wed), str(self.thu)])
        self.assertTrue(all(d["reason"] for d in result["skipped"]))
        self.assertEqual(list(DailySnapshot.objects.filter(date__gte=self.wed).values()), old)
        price.price = Decimal("0.01")
        price.save()
        self.assertEqual(self.recalculate(self.wed, self.thu)["skipped"], [])

    def test_authentication_and_invalid_ranges(self) -> None:
        """Reject malformed, empty, reversed and overlong requests before any writes."""
        for body in (
            {},
            {"from_date": str(self.tue)},
            {"from_date": "", "to_date": str(self.tue)},
            {"from_date": "2026-02-30", "to_date": str(self.tue)},
            {"from_date": "20261117", "to_date": str(self.tue)},
            {"from_date": str(self.thu), "to_date": str(self.tue)},
            {"from_date": str(self.tue), "to_date": str(self.tue + timedelta(days=365))},
            {"from_date": str(self.tue), "to_date": str(self.tue + timedelta(days=399))},
        ):
            with self.subTest(body=body):
                response = self.client.post(self.url, body, content_type="application/json")
                self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.client.logout()
        response = self.client.post(
            self.url,
            {"from_date": str(self.wed), "to_date": str(self.wed)},
            content_type="application/json",
        )
        self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)
        self.assertFalse(DailySnapshot.objects.exists())

    def test_inclusive_year_limit_counts_leap_day(self) -> None:
        """Count calendar days, including February 29, independently of the future-date guard."""
        start, end = date(2024, 1, 1), date(2024, 12, 31)
        response = self.client.post(
            self.url,
            {"from_date": str(start), "to_date": str(end)},
            content_type="application/json",
        )
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn("365", response.json()["to_date"][0])
        self.assertFalse(DailySnapshot.objects.exists())

        days = [start + timedelta(days=offset) for offset in range(365)]
        result = self.recalculate(start, end - timedelta(days=1))
        self.assertEqual(
            result, {"total": 365, "recalculated": [str(day) for day in days], "skipped": []}
        )
        rows = DailySnapshot.objects.filter(user=self.user).order_by("date")
        self.assertEqual(list(rows.values_list("date", flat=True)), days)
