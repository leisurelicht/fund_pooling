"""Use the scheduled command and public ledger writes on the same PostgreSQL book."""

from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from io import StringIO
from threading import Event
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch
from uuid import uuid4

from django.core.management import CommandError, call_command
from django.db import IntegrityError, connection, connections, transaction
from django.test import TransactionTestCase
from django.urls import reverse
from django.utils import timezone

from accounts.locks import lock_user
from market_data.calendar import SHANGHAI, Calendar
from market_data.models import Asset, AssetRule, FxRate
from portfolio.domain.ledger import load_ledger
from portfolio.domain.sip_quota import assign_slot
from portfolio.domain.sips import DueDeduction
from portfolio.models import SIPPlan, SIPStatusChange, Transaction, UserSettings
from portfolio.tests.helpers.confirmation_book import ConfirmationBook


def run_day(day: date) -> str:
    """Go through management command discovery and its real date parser."""
    output = StringIO()
    call_command("generate_sip_orders", "--date", day.isoformat(), stdout=output)
    return output.getvalue()


class ScheduledDeductionTests(ConfirmationBook, TransactionTestCase):
    """Exercise actual calendar dates, transaction facts, slot history and competing writers."""

    def setUp(self) -> None:
        """Make one weekly plan and a logged-in client for this book."""
        self.seed()
        self.plan = SIPPlan.objects.create(
            user=self.user,
            asset=self.asset,
            channel=self.bank,
            start_date=self.mon - timedelta(weeks=11),
            amount=500,
            frequency="weekly",
            deduction_day=1,
            end_type="by_count",
            end_count=12,
        )

    def row(self, day: date) -> dict[str, Any]:
        """Read today's real card through the normal paginated route."""
        with patch("portfolio.views.sips.timezone", SimpleNamespace(localdate=lambda **_: day)):
            rows = self.client.get(reverse("portfolio:sip-plan-list")).json()["results"]
            return next(r for r in rows if r["id"] == self.plan.pk)

    def status(self, state: str) -> int:
        """Change lifecycle through the public endpoint."""
        return self.client.patch(
            reverse("portfolio:sip-plan-update", args=[self.plan.pk]),
            {"status": state},
            content_type="application/json",
        ).status_code

    def action(
        self, order: Transaction, action: str, *, occurred_on: date | None = None, **data: Any
    ) -> Any:
        """Post an outcome with its actual audit clock on the scenario's operation day."""
        clock = (
            patch(
                "django.utils.timezone.now",
                return_value=datetime.combine(occurred_on, time(12), SHANGHAI),
            )
            if occurred_on
            else nullcontext()
        )
        with clock:
            return self.client.post(
                reverse("portfolio:transaction-" + action, args=[order.pk]),
                data,
                content_type="application/json",
            )

    def eleven(self) -> None:
        """Populate the existing settled installments before reserving the twelfth."""
        for week in range(1, 12):
            self.order(
                "buy",
                sip_plan=self.plan,
                source="sip",
                trade_date=self.mon - timedelta(weeks=week),
                status="confirmed",
                amount=500,
                shares=50,
                nav=10,
            )

    def test_target_due_failure_and_partial_confirmation(self) -> None:
        """11 + 1 stops scheduling. Failure releases a place for the next original date."""
        self.eleven()
        run_day(self.mon)
        order = self.plan.transactions.get(status="pending")
        next_week = self.mon + timedelta(weeks=1)
        run_day(next_week)
        self.assertEqual(self.plan.transactions.count(), 12)
        self.assertEqual(self.row(self.tue)["due_unconfirmed"], 0)
        row = self.row(self.wed)
        self.assertEqual(
            (
                row["confirmed_count"],
                row["pending_count"],
                row["due_unconfirmed"],
                row["next_deduction_date"],
            ),
            (11, 1, 1, None),
        )
        self.assertEqual(
            self.action(order, "confirm", outcome="failed", failed_on=str(self.mon)).status_code,
            200,
        )
        run_day(self.mon)
        run_day(next_week)
        run_day(next_week)
        replacement = self.plan.transactions.get(status="pending")
        self.assertEqual(order.status_changes.get().replacement_id, replacement.pk)
        values: dict[str, Any] = dict(
            confirmed_amount=300, shares=30, nav=10, confirm_date=str(next_week)
        )
        for _ in range(2):
            self.assertEqual(self.action(replacement, "confirm", **values).status_code, 200)
        run_day(next_week + timedelta(weeks=1))
        row = self.row(next_week)
        self.assertEqual(
            (row["status"], row["confirmed_count"], row["pending_count"], row["total_invested"]),
            ("ended", 12, 0, "5800.00"),
        )

    def test_reconciliation_of_automatic_replacements(self) -> None:
        """Every verified disposition preserves the slot history and the original target."""
        for decision, states in [
            ("original_only", ("pending", "voided")),
            ("replacement_only", ("voided", "pending")),
            ("both", ("pending", "pending")),
        ]:
            with self.subTest(decision=decision):
                self.plan = SIPPlan.objects.create(
                    user=self.user,
                    asset=self.asset,
                    channel=self.bank,
                    amount=500,
                    start_date=self.mon - timedelta(weeks=11),
                    frequency="weekly",
                    deduction_day=1,
                    end_type="by_count",
                    end_count=12,
                )
                self.eleven()
                run_day(self.mon)
                original = self.plan.transactions.get(status="pending")
                void_id = self.action(original, "void", occurred_on=self.tue).json()[
                    "restorable_void_id"
                ]
                run_day(self.mon)
                self.assertFalse(self.plan.transactions.filter(status="pending").exists())
                run_day(self.mon + timedelta(weeks=1))
                replacement = self.plan.transactions.get(status="pending")
                conflict = self.action(original, "restore", void_id=void_id)
                self.assertEqual(conflict.status_code, 409)
                evidence = conflict.json()
                self.assertEqual(
                    (evidence["original"]["id"], evidence["replacement"]["id"]),
                    (original.pk, replacement.pk),
                )
                data = dict(
                    void_id=void_id,
                    decision=decision,
                    client_request_id=str(uuid4()),
                    replacement_id=replacement.pk,
                    original_version=evidence["original"]["version"],
                    replacement_version=evidence["replacement"]["version"],
                )
                self.assertEqual(self.action(original, "restore", **data).status_code, 200)
                run_day(self.mon + timedelta(weeks=2))
                original.refresh_from_db()
                replacement.refresh_from_db()
                self.assertEqual((original.status, replacement.status), states)
                self.assertEqual(self.plan.transactions.count(), 13)
                for debit in self.plan.transactions.filter(status="pending"):
                    self.assertEqual(
                        self.action(
                            debit, "confirm", confirm_date=str(debit.trade_date), shares=50, nav=10
                        ).status_code,
                        200,
                    )
                self.assertEqual(
                    self.plan.transactions.filter(status="confirmed").count(),
                    11 + states.count("pending"),
                )
                run_day(self.mon + timedelta(weeks=3))
                self.assertEqual(self.plan.transactions.count(), 13)

    def test_joint_calendars_and_cross_period_collision(self) -> None:
        """Spring Festival fills only the newly opened period, including the US Monday closure."""
        self.plan = SIPPlan.objects.create(
            user=self.user,
            asset=self.asset,
            channel=self.bank,
            amount=500,
            frequency="weekly",
            deduction_day=1,
            start_date=date(2024, 2, 5),
        )
        foreign = Asset.objects.create(code="USIP", type="qdii", name="海外", market="US")
        foreign_plan = SIPPlan.objects.create(
            user=self.user,
            asset=foreign,
            channel=self.bank,
            start_date=self.plan.start_date,
            amount=500,
            frequency="weekly",
            deduction_day=1,
        )
        closed = date(2024, 2, 12)
        for day in range(7):
            run_day(closed + timedelta(days=day))
        self.assertEqual(Transaction.objects.filter(source="sip").count(), 0)
        opening = date(2024, 2, 19)
        run_day(opening)
        run_day(opening)
        run_day(opening + timedelta(days=1))
        self.assertEqual(self.plan.transactions.get().trade_date, opening)
        self.assertEqual(foreign_plan.transactions.get().trade_date, date(2024, 2, 20))
        with patch(
            "portfolio.views.sips.timezone",
            SimpleNamespace(localdate=lambda **_: date(2024, 2, 20)),
        ):
            rows = self.client.get(reverse("portfolio:sip-plan-list")).json()["results"]
        self.assertTrue(
            all(
                r["last_skip_reason"] == "postpone_exceeded"
                and r["last_skip_scheduled_date"] == str(closed)
                for r in rows
                if r["id"] in (self.plan.pk, foreign_plan.pk)
            )
        )

    def test_fx_observation_retry_and_blocked_products(self) -> None:
        """A missing dated quote leaves a durable reason until a real debit occupies that day."""
        self.asset.currency = "USD"
        self.asset.save(update_fields=["currency"])
        self.plan = SIPPlan.objects.create(
            user=self.user,
            asset=self.asset,
            channel=self.bank,
            amount=500,
            start_date=self.mon - timedelta(days=2),
            frequency="weekly",
            deduction_day=6,
        )
        # Isolate this plan's missing-rate result from the ordinary Monday fixture.
        SIPPlan.objects.exclude(pk=self.plan.pk).update(status="paused")
        FxRate.objects.create(base="USD", quote="CNY", date=self.tue, rate=9)
        for _ in range(2):
            self.assertIn("缺汇率 1", run_day(self.mon))
        row = self.row(self.mon)
        self.assertEqual(
            (row["last_skip_reason"], row["last_skip_scheduled_date"]),
            ("fx_unavailable", "2026-11-14"),
        )
        self.assertTrue(row["show_last_skip"])
        self.assertEqual(row["next_deduction_date"], "2026-11-23")
        self.assertIsNone(row["current_postponement"])
        self.assertEqual(self.plan.fx_skips.count(), 1)
        FxRate.objects.create(base="USD", quote="CNY", date=self.mon - timedelta(days=3), rate=7)
        run_day(self.mon)
        self.assertEqual(self.plan.transactions.get().fx_rate, 7)
        self.assertIsNone(self.row(self.mon)["last_skip_reason"])
        self.assertEqual(
            self.row(self.mon)["current_postponement"],
            {"scheduled": "2026-11-14", "execution": "2026-11-16"},
        )
        for state in ["suspended", "liquidated"]:
            self.asset.status = state
            self.asset.save(update_fields=["status"])
            run_day(self.mon + timedelta(weeks=1))
            self.assertEqual(self.plan.transactions.count(), 1)

    def test_first_usd_debit_without_holdings(self) -> None:
        """An enabled plan preloads the last published rate before its first debit."""
        Transaction.objects.filter(user=self.user, type="opening_balance").delete()
        self.plan.delete()
        self.asset.currency = "USD"
        self.asset.save(update_fields=["currency"])
        self.plan = SIPPlan.objects.create(
            user=self.user,
            asset=self.asset,
            channel=self.bank,
            amount=500,
            frequency="daily",
            start_date=self.mon,
        )
        previous = self.mon - timedelta(days=3)
        with patch(
            "market_data.providers.sources.usd_cny_rates", return_value={previous: Decimal(7)}
        ) as rates:
            call_command("settle_snapshot", "--sync", "--date", str(previous), stdout=StringIO())
            rates.assert_called_once_with({previous})
        run_day(self.mon)
        order = self.plan.transactions.get()
        self.assertEqual((order.trade_date, order.fx_rate), (self.mon, 7))
        self.assertEqual(load_ledger(self.user, self.mon).in_transit, 3500)

    def test_missing_rate_backfill_keeps_original_amount(self) -> None:
        """Changing the next installment cannot change a debit awaiting an earlier quote."""
        Transaction.objects.filter(user=self.user, type="opening_balance").delete()
        self.asset.currency = "USD"
        self.asset.save(update_fields=["currency"])
        self.assertIn("缺汇率 1", run_day(self.mon))
        self.edit_terms(self.plan, amount="800")
        self.assertIn("缺汇率 1", run_day(self.mon))
        self.assertEqual(self.plan.fx_skips.get().amount, 500)
        settings = UserSettings.objects.create(user=self.user, fx_sync_enabled=False)
        with patch(
            "market_data.providers.sources.usd_cny_rates",
            return_value={self.mon: Decimal(7), self.tue: Decimal(8)},
        ) as rates:
            call_command("settle_snapshot", "--sync", "--date", str(self.tue), stdout=StringIO())
            rates.assert_not_called()
            settings.fx_sync_enabled = True
            settings.save(update_fields=["fx_sync_enabled"])
            call_command("settle_snapshot", "--sync", "--date", str(self.tue), stdout=StringIO())
            rates.assert_called_once_with({self.mon, self.tue})
        run_day(self.mon)
        run_day(self.mon)
        self.assertEqual(self.plan.transactions.get().amount, 500)
        self.assertEqual(load_ledger(self.user, self.mon).in_transit, 3500)
        following = self.mon + timedelta(weeks=1)
        run_day(following)
        self.assertEqual(self.plan.transactions.get(trade_date=following).amount, 800)

    def test_daily_fx_skip_uses_saved_amount(self) -> None:
        """Show a missed daily deduction and use its original amount after a plan edit."""
        self.asset.currency = "USD"
        self.asset.save(update_fields=["currency"])
        self.plan = SIPPlan.objects.create(
            user=self.user,
            asset=self.asset,
            channel=self.bank,
            start_date=self.mon,
            amount=300,
            frequency="daily",
        )
        run_day(self.tue)
        row = self.row(self.tue)
        self.assertTrue(row["show_last_skip"])
        self.assertEqual(row["last_skip_reason"], "fx_unavailable")
        self.assertEqual(row["next_deduction_date"], str(self.wed))
        self.assertEqual(self.plan.fx_skips.get().amount, 300)
        self.plan.amount = 450
        self.plan.save(update_fields=["amount"])
        FxRate.objects.create(base="USD", quote="CNY", date=self.tue, rate=7)
        run_day(self.tue)
        self.assertEqual(self.plan.transactions.get().amount, 300)
        self.assertFalse(self.row(self.tue)["show_last_skip"])

    def test_product_application_calendar_and_cutoff(self) -> None:
        """Deduct on the plan calendar, then resolve T on the product calendar at 09:00."""
        self.plan = SIPPlan.objects.create(
            user=self.user,
            asset=self.asset,
            channel=self.bank,
            amount=500,
            start_date=self.mon,
            frequency="weekly",
            deduction_day=4,
        )
        closed = date(2026, 11, 26)
        AssetRule.objects.create(
            asset=self.asset,
            effective_from=self.mon,
            announcement="联合开放",
            open_calendar="CN_US",
            cutoff_time=time(15),
            confirmation_days=1,
        )
        run_day(closed)
        order = self.plan.transactions.get()
        self.assertEqual(
            (order.trade_date, order.effective_application_date), (closed, date(2026, 11, 27))
        )
        self.assertEqual(self.row(date(2026, 11, 30))["due_unconfirmed"], 0)
        self.assertEqual(self.row(date(2026, 12, 1))["due_unconfirmed"], 1)
        following = closed + timedelta(weeks=1)
        AssetRule.objects.create(
            asset=self.asset,
            effective_from=following,
            announcement="截止时刻提前",
            open_calendar="CN",
            cutoff_time=time(9),
        )
        run_day(following)
        self.assertEqual(
            self.plan.transactions.get(trade_date=following).effective_application_date,
            following + timedelta(days=1),
        )

    def test_end_date_and_postponement(self) -> None:
        """Both paused and active expire; an order on the inclusive cutoff can still confirm."""
        end = date(2025, 6, 30)
        for weekday, deadline, state, paid in [
            (1, end, "active", True),
            (7, end, "active", True),
            (7, end - timedelta(days=1), "active", False),
            (1, end, "paused", False),
        ]:
            with self.subTest(weekday=weekday, deadline=deadline, state=state):
                plan = SIPPlan.objects.create(
                    user=self.user,
                    asset=self.asset,
                    channel=self.bank,
                    start_date=end - timedelta(weeks=1),
                    amount=500,
                    frequency="weekly",
                    deduction_day=weekday,
                    end_date=deadline,
                    end_type="by_date",
                    status=state,
                )
                run_day(end - timedelta(days=1))
                run_day(end)
                run_day(end)
                run_day(end + timedelta(days=1))
                plan.refresh_from_db()
                self.assertEqual((plan.status, plan.transactions.count()), ("ended", int(paid)))
                if paid:
                    order = plan.transactions.get()
                    self.assertEqual(order.trade_date, end)
                    self.assertEqual(
                        self.action(
                            order, "confirm", shares=50, nav=10, confirm_date="2025-07-01"
                        ).status_code,
                        200,
                    )
                    plan.refresh_from_db()
                    self.assertEqual(plan.status, "ended")

    def race(self, first: Callable[[], Any], second: Callable[[], Any]) -> tuple[Any, Any]:
        """Hold the real book/plan locks until the other connection reaches its book lock."""
        requested = Event()

        def observe(execute: Callable[..., Any], sql: str, *args: Any) -> Any:
            if "FOR UPDATE" in sql and '"auth_user"' in sql:
                requested.set()
            return execute(sql, *args)

        def waiter() -> Any:
            try:
                with connection.execute_wrapper(observe):
                    return second()
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=1) as pool:
            with transaction.atomic():
                lock_user(self.user.pk)
                SIPPlan.objects.select_for_update().get(pk=self.plan.pk)
                task = pool.submit(waiter)
                self.assertTrue(requested.wait(10), "second connection must reach the book lock")
                result = first()
            return result, task.result(timeout=10)

    def test_pause_and_end_contend_in_both_orders(self) -> None:
        """An earlier state change cancels generation; an earlier debit survives for processing."""
        for state in ["paused", "ended"]:
            for generate_first in [False, True]:
                with self.subTest(state=state, generate_first=generate_first):
                    self.plan = SIPPlan.objects.create(
                        user=self.user,
                        asset=self.asset,
                        channel=self.bank,
                        start_date=self.mon,
                        amount=500,
                        frequency="weekly",
                        deduction_day=1,
                    )

                    def transition(target: str = state) -> int:
                        return self.status(target)

                    def command() -> str:
                        return run_day(self.mon)

                    if generate_first:
                        _, code = self.race(command, transition)
                    else:
                        code, _ = self.race(transition, command)
                    self.assertEqual(code, 200)
                    self.assertEqual(self.plan.transactions.count(), int(generate_first))
                    if generate_first:
                        order = self.plan.transactions.get()
                        response = (
                            self.action(order, "void")
                            if state == "paused"
                            else self.action(
                                order, "confirm", confirm_date=str(self.tue), nav=10, shares=50
                            )
                        )
                        self.assertEqual(response.status_code, 200)

    def test_void_restore_compete_with_automatic_replacement(self) -> None:
        """A queued command respects both the freed slot and one reclaimed by its original row."""
        self.eleven()
        self.race(lambda: run_day(self.mon), lambda: run_day(self.mon))
        original = self.plan.transactions.get(status="pending")
        next_week = self.mon + timedelta(weeks=1)
        _, released = self.race(
            lambda: run_day(next_week), lambda: self.action(original, "void", occurred_on=next_week)
        )
        void_id = released.json()["restorable_void_id"]
        self.assertEqual(self.plan.transactions.count(), 12)
        restored, _ = self.race(
            lambda: self.action(original, "restore", occurred_on=next_week, void_id=void_id),
            lambda: run_day(next_week),
        )
        self.assertEqual((restored.status_code, self.plan.transactions.count()), (200, 12))
        released, _ = self.race(
            lambda: self.action(original, "void", occurred_on=next_week), lambda: run_day(next_week)
        )
        void_id = released.json()["restorable_void_id"]
        replacement = self.plan.transactions.get(status="pending")
        self.assertEqual(original.status_changes.get(pk=void_id).replacement_id, replacement.pk)
        self.assertEqual(self.action(replacement, "void", occurred_on=next_week).status_code, 200)
        self.assertEqual(
            self.action(original, "restore", occurred_on=next_week, void_id=void_id).status_code,
            200,
        )
        void_id = self.action(original, "void", occurred_on=next_week).json()["restorable_void_id"]
        later = next_week + timedelta(weeks=1)
        _, conflict = self.race(
            lambda: run_day(later),
            lambda: self.action(original, "restore", occurred_on=next_week, void_id=void_id),
        )
        self.assertEqual(conflict.status_code, 409)
        actual = self.plan.transactions.get(status="pending")
        self.assertEqual(
            (actual.pk, actual.trade_date), (conflict.json()["replacement"]["id"], later)
        )

    def test_manual_backfill_contends_and_resumption_excludes_original_day(self) -> None:
        """Resumption excludes today. Manual and auto writers compete for the last place."""
        self.plan.delete()  # no debit from the separate default fixture in the cash total
        self.plan = SIPPlan.objects.create(
            user=self.user,
            asset=self.asset,
            channel=self.bank,
            amount=500,
            start_date=self.mon,
            frequency="weekly",
            deduction_day=1,
            status="paused",
            end_type="by_count",
            end_count=2,
        )
        # The test changes status and target on its business dates. Map just those SQL
        # window timestamps to the scripted days while preserving all ledger event dates.
        original_date = timezone.localdate
        window_dates: dict[datetime | None, date] = {}

        def scenario_day(value: datetime | None = None) -> date:
            return window_dates.get(value) or original_date(value)

        calendar = patch("portfolio.domain.sips.timezone.localdate", side_effect=scenario_day)
        calendar.start()
        self.addCleanup(calendar.stop)
        with patch("portfolio.views.sips.timezone.localdate", return_value=self.mon):
            self.assertEqual(self.status("active"), 200)
        self.plan.refresh_from_db()
        window_dates[self.plan.schedule_known_since] = self.mon
        run_day(self.mon)
        self.assertFalse(self.plan.transactions.exists())
        payload = dict(
            type="buy",
            venue="otc",
            amount=500,
            asset_code=self.asset.code,
            channel_id=self.bank.pk,
            sip_plan_id=self.plan.pk,
            trade_date=str(self.mon),
            client_request_id=str(uuid4()),
        )

        def post() -> int:
            return self.client.post(
                reverse("portfolio:transaction-create"), payload, content_type="application/json"
            ).status_code

        self.assertEqual(post(), 201)
        self.assertEqual(post(), 200)
        run_day(self.mon)
        self.assertEqual(load_ledger(self.user, self.mon).in_transit, 500)
        following = self.mon + timedelta(weeks=1)
        payload.update(trade_date=str(following), client_request_id=str(uuid4()))
        _, code = self.race(lambda: run_day(following), post)
        self.assertEqual(code, 409)
        self.assertEqual(self.plan.transactions.count(), 2)
        self.assertEqual(self.plan.transactions.get(trade_date=following).amount, 500)

        third = following + timedelta(weeks=1)
        self.plan.end_count = 3
        self.plan.save(update_fields=["end_count"])
        self.plan.refresh_from_db()
        window_dates[self.plan.schedule_known_since] = third - timedelta(days=1)
        payload.update(trade_date=str(third), amount=300, client_request_id=str(uuid4()))
        code, _ = self.race(post, lambda: run_day(third))
        self.assertEqual(code, 201)
        self.assertEqual(self.plan.transactions.get(trade_date=third).amount, 300)
        self.assertEqual(self.plan.transactions.count(), 3)

    def test_resumed_biweekly_excludes_postponed_prior_period(self) -> None:
        """A Sunday resumption excludes Saturday's postponed debit and keeps the two-week anchor."""
        self.plan = SIPPlan.objects.create(
            user=self.user,
            asset=self.asset,
            channel=self.bank,
            amount=500,
            status="paused",
            frequency="biweekly",
            deduction_day=6,
            start_date=date(2026, 11, 23),
        )
        # The database timestamps its version window at the actual test time.
        # Interpret that single transition on the simulated Sunday as well as the API request.
        with patch("django.utils.timezone.localdate", return_value=date(2026, 11, 29)):
            self.assertEqual(self.status("active"), 200)
            for day in [date(2026, 11, 30), date(2026, 12, 7), date(2026, 12, 12)]:
                run_day(day)
            self.assertFalse(self.plan.transactions.exists())
            for _ in range(2):
                run_day(date(2026, 12, 14))
        self.assertEqual(self.plan.transactions.get().amount, 500)

    def test_daily_and_fixed_skip_require_joint_opening(self) -> None:
        """Neither Thanksgiving nor a weekend becomes a daily or skipped weekly installment."""
        foreign = Asset.objects.create(code="DAILYUS", name="海外", type="qdii", market="US")
        daily = SIPPlan.objects.create(
            user=self.user,
            asset=foreign,
            channel=self.bank,
            amount=500,
            start_date=date(2026, 11, 26),
            frequency="daily",
        )
        weekly = SIPPlan.objects.create(
            user=self.user,
            asset=foreign,
            channel=self.bank,
            amount=500,
            start_date=date(2026, 11, 26),
            frequency="weekly",
            deduction_day=4,
            on_non_trading="skip",
        )
        for day in [date(2026, 11, 26), date(2026, 11, 27), date(2026, 11, 28), date(2026, 12, 3)]:
            run_day(day)
        self.assertEqual(
            list(daily.transactions.order_by("trade_date").values_list("trade_date", flat=True)),
            [date(2026, 11, 27), date(2026, 12, 3)],
        )
        self.assertEqual(weekly.transactions.get().trade_date, date(2026, 12, 3))

    def test_failed_slot_write_rolls_back_and_does_not_starve_next_plan(self) -> None:
        """A failed booking leaves both tables empty for this plan; rerun only fills its gap."""
        other = SIPPlan.objects.create(
            user=self.user,
            asset=self.asset,
            channel=self.bank,
            amount=400,
            frequency="weekly",
            deduction_day=1,
            start_date=self.mon,
        )

        def fail_one(
            plan: SIPPlan, order: Transaction, *, automatic: DueDeduction | None = None
        ) -> None:
            if plan.pk == self.plan.pk:
                raise IntegrityError("slot write failed")
            assign_slot(plan, order, automatic=automatic)

        with (
            patch("portfolio.domain.sip_quota.assign_slot", side_effect=fail_one),
            self.assertRaises(CommandError),
        ):
            call_command(
                "generate_sip_orders", "--date", str(self.mon), stderr=StringIO(), stdout=StringIO()
            )
        self.assertFalse(self.plan.transactions.exists())
        self.assertFalse(self.plan.slots.exists())
        self.assertEqual(other.transactions.get().amount, 400)
        run_day(self.mon)
        self.assertEqual(self.plan.transactions.get().amount, 500)
        self.assertEqual(other.transactions.count(), 1)

    def test_later_failure_cannot_free_a_slot_for_a_past_execution(self) -> None:
        """The November 24 platform failure can fund November 30, never November 23."""
        self.plan = self.november_plan(1)
        run_day(self.mon)
        original = self.plan.transactions.get()
        missed = self.mon + timedelta(weeks=1)
        following = missed + timedelta(weeks=1)
        run_day(missed)
        result = self.action(
            original, "confirm", outcome="failed", failed_on=str(missed + timedelta(days=1))
        )
        self.assertEqual(result.status_code, 200)
        run_day(missed)
        self.assertEqual(self.plan.transactions.count(), 1)
        self.assertIsNone(original.status_changes.get().replacement_id)
        run_day(following)
        replacement = self.plan.transactions.get(status="pending")
        self.assertEqual(
            (replacement.trade_date, original.status_changes.get().replacement_id),
            (following, replacement.pk),
        )

    def test_void_after_postponement_cannot_backdate_replacement(self) -> None:
        """Saturday had room, but a real Sunday debit occupied the slot on Monday's execution."""
        saturday = self.mon - timedelta(days=2)
        self.plan = SIPPlan.objects.create(
            user=self.user,
            asset=self.asset,
            channel=self.bank,
            amount=500,
            start_date=saturday,
            frequency="weekly",
            deduction_day=6,
            end_type="by_count",
            end_count=1,
        )
        payload = dict(
            type="buy",
            venue="otc",
            trade_date=str(saturday + timedelta(days=1)),
            amount=500,
            asset_code=self.asset.code,
            channel_id=self.bank.pk,
            sip_plan_id=self.plan.pk,
        )
        response = self.client.post(
            reverse("portfolio:transaction-create"), payload, content_type="application/json"
        )
        self.assertEqual(response.status_code, 201)
        order = self.plan.transactions.get()
        run_day(self.mon)
        self.assertEqual(self.action(order, "void", occurred_on=self.tue).status_code, 200)
        run_day(self.mon)
        self.assertEqual(self.plan.transactions.count(), 1)
        run_day(self.mon + timedelta(weeks=1))
        replacement = self.plan.transactions.get(status="pending")
        self.assertEqual(order.status_changes.get().replacement_id, replacement.pk)
        self.assertEqual(replacement.trade_date, self.mon + timedelta(weeks=1))

    def test_backdated_retry_cannot_overfill_later_history_or_adopt_future_release(self) -> None:
        """Book a genuinely unused place without taking capacity from a later date."""
        self.plan = self.november_plan(2)
        for weeks in [1, 2]:
            paid = self.mon + timedelta(weeks=weeks)
            run_day(paid)
            future = self.plan.transactions.get(trade_date=paid)
            self.assertEqual(
                self.action(
                    future, "confirm", outcome="failed", failed_on=str(paid + timedelta(days=1))
                ).status_code,
                200,
            )
        # There was always spare capacity, but neither of the two releases existed on Monday.
        run_day(self.mon)
        self.assertEqual(self.plan.transactions.get(status="pending").trade_date, self.mon)
        self.assertTrue(
            all(
                row.status_changes.get().replacement_id is None
                for row in self.plan.transactions.filter(status="failed")
            )
        )
        # A target of one was fully occupied during the intervening week. Even an initially
        # empty date cannot receive a still-pending debit that would have overfilled that week.
        capped = SIPPlan.objects.create(
            user=self.user,
            asset=self.asset,
            channel=self.bank,
            frequency="weekly",
            deduction_day=1,
            start_date=self.mon,
            amount=500,
            end_type="by_count",
            end_count=1,
        )
        later = self.mon + timedelta(weeks=1)
        run_day(later)
        future = capped.transactions.get()
        self.assertEqual(
            self.action(
                future, "confirm", outcome="failed", failed_on=str(later + timedelta(days=1))
            ).status_code,
            200,
        )
        run_day(self.mon)
        self.assertEqual(capped.transactions.count(), 1)

    def test_two_releases_attach_to_their_own_execution_dates(self) -> None:
        """The second slot was still occupied when the first replacement was due."""
        self.plan = self.november_plan(2)
        run_day(date(2026, 11, 2))
        run_day(date(2026, 11, 9))
        a, b = self.plan.transactions.order_by("trade_date")
        av = self.action(a, "void", occurred_on=date(2026, 11, 10)).json()["restorable_void_id"]
        bv = self.action(b, "void", occurred_on=date(2026, 11, 17)).json()["restorable_void_id"]
        for day in [self.mon, self.mon + timedelta(weeks=1)]:
            run_day(day)
            run_day(day)
        c, d = self.plan.transactions.filter(status="pending").order_by("trade_date")
        for original, void_id, expected in [(a, av, c), (b, bv, d)]:
            self.assertEqual(original.status_changes.get(pk=void_id).replacement_id, expected.pk)
            preview = self.action(original, "restore", void_id=void_id)
            self.assertEqual(preview.status_code, 409)
            self.assertEqual(preview.json()["replacement"]["id"], expected.pk)

        review = self.action(a, "restore", void_id=av).json()
        action = dict(
            void_id=av,
            replacement_id=c.pk,
            decision="original_only",
            original_version=review["original"]["version"],
            replacement_version=review["replacement"]["version"],
            client_request_id=str(uuid4()),
        )
        self.assertEqual(self.action(a, "restore", **action).status_code, 200)
        for order, state in [(a, "pending"), (b, "voided"), (c, "voided"), (d, "pending")]:
            order.refresh_from_db()
            self.assertEqual(order.status, state)

    def november_plan(self, target: int | None) -> SIPPlan:
        """Create the original version before any simulated change in December."""
        return SIPPlan.objects.create(
            user=self.user,
            asset=self.asset,
            channel=self.bank,
            start_date=date(2026, 11, 2),
            frequency="weekly",
            deduction_day=1,
            amount=500,
            end_type="by_count" if target else "unlimited",
            end_count=target,
        )

    def edit_terms(self, plan: SIPPlan, **fields: Any) -> None:
        """Use the shared API and the actual version window recorded by PostgreSQL."""
        result = self.client.patch(
            reverse("portfolio:sip-plan-update", args=[plan.pk]),
            fields,
            content_type="application/json",
        )
        self.assertEqual(result.status_code, 200, result.content)

    def test_changed_count_limits_apply_only_in_their_own_windows(self) -> None:
        """Expansion cannot revive a full date; reduction preserves previously available room."""
        full = self.november_plan(1)
        run_day(date(2026, 11, 2))
        run_day(date(2026, 11, 9))
        self.edit_terms(full, end_count=2)
        run_day(date(2026, 11, 9))
        self.assertEqual(full.transactions.count(), 1)
        # PostgreSQL timestamps the edit with its own clock. Check a trading
        # Monday strictly after the actual change, not a hardcoded future date.
        boundary = timezone.localdate(full.past_schedules.get().ended_at)
        following = boundary + timedelta(days=7 - boundary.weekday())
        calendar = Calendar()
        while not calendar.is_open("CN", following):
            following += timedelta(weeks=1)
        run_day(following)
        self.assertEqual(full.transactions.get(status="pending", trade_date=following).amount, 500)

        earlier = self.november_plan(3)
        self.asset.currency = "USD"
        self.asset.save(update_fields=["currency"])
        run_day(date(2026, 11, 2))
        self.assertTrue(earlier.fx_skips.exists())
        FxRate.objects.create(base="USD", quote="CNY", date=date(2026, 11, 9), rate=7)
        run_day(date(2026, 11, 9))
        run_day(self.mon)
        for paid in earlier.transactions.all():
            self.assertEqual(self.action(paid, "void", occurred_on=self.wed).status_code, 200)
        self.edit_terms(earlier, end_count=2)
        FxRate.objects.create(base="USD", quote="CNY", date=date(2026, 11, 2), rate=7)
        run_day(date(2026, 11, 2))
        self.assertEqual(earlier.transactions.get(status="pending").trade_date, date(2026, 11, 2))

    def test_later_booked_replacement_keeps_its_slot(self) -> None:
        """An already claimed A slot cannot be given to C when replaying an earlier date."""
        plan = self.november_plan(2)
        for day in [date(2026, 11, 2), date(2026, 11, 9)]:
            run_day(day)
        a, b = plan.transactions.order_by("trade_date")
        av = self.action(a, "void", occurred_on=date(2026, 11, 10)).json()["restorable_void_id"]
        bv = self.action(b, "void", occurred_on=date(2026, 11, 11)).json()["restorable_void_id"]
        later = self.mon + timedelta(weeks=1)
        run_day(later)
        d = plan.transactions.get(trade_date=later)
        self.assertEqual(a.status_changes.get(pk=av).replacement_id, d.pk)
        run_day(self.mon)
        c = plan.transactions.get(trade_date=self.mon)
        self.assertEqual(b.status_changes.get(pk=bv).replacement_id, c.pk)
        self.assertEqual(self.action(a, "restore", void_id=av).json()["replacement"]["id"], d.pk)
        self.assertEqual(self.action(b, "restore", void_id=bv).json()["replacement"]["id"], c.pk)

    def test_missing_quote_replay_preserves_the_later_independent_debit(self) -> None:
        """Restore reviews the backfilled USD debit in each statement, leaving November 16 alone."""
        self.asset.currency = "USD"
        self.asset.save(update_fields=["currency"])
        decisions = {
            "original_only": ("pending", "voided"),
            "replacement_only": ("voided", "pending"),
            "both": ("pending", "pending"),
        }
        cases = {}
        missing = date(2026, 11, 9)
        for decision in decisions:
            plan = self.november_plan(2)
            entered = self.client.post(
                reverse("portfolio:transaction-create"),
                dict(
                    type="buy",
                    venue="otc",
                    trade_date="2026-11-02",
                    amount=500,
                    fx_rate="6.80",
                    asset_code=self.asset.code,
                    channel_id=self.bank.pk,
                    sip_plan_id=plan.pk,
                ),
                content_type="application/json",
            )
            self.assertEqual(entered.status_code, 201, entered.content)
            original = plan.transactions.get()
            void_id = self.action(original, "void", occurred_on=date(2026, 11, 3)).json()[
                "restorable_void_id"
            ]
            cases[decision] = plan, original, void_id
        run_day(missing)
        FxRate.objects.create(base="USD", quote="CNY", rate=7, date=self.mon)
        run_day(self.mon)
        for plan, original, void_id in cases.values():
            self.assertEqual(plan.fx_skips.get().execution, missing)
            independent = plan.transactions.get(trade_date=self.mon)
            release = original.status_changes.get(pk=void_id)
            self.assertIsNone(release.replacement_id)
            self.assertNotEqual(independent.installment_slot.slot, release.quota_slot)
        FxRate.objects.create(base="USD", quote="CNY", rate="6.85", date=missing)
        run_day(missing)
        run_day(missing)
        for decision, (plan, original, void_id) in cases.items():
            with self.subTest(decision=decision):
                backfill = plan.transactions.get(trade_date=missing)
                self.assertEqual((backfill.amount, str(backfill.fx_rate)), (500, "6.850000"))
                independent = plan.transactions.get(trade_date=self.mon)
                independent_slot = independent.installment_slot.slot
                release = original.status_changes.get(pk=void_id)
                self.assertEqual(
                    (release.replacement_id, release.quota_slot),
                    (backfill.pk, backfill.installment_slot.slot),
                )
                preview = self.action(original, "restore", void_id=void_id)
                self.assertEqual(preview.status_code, 409)
                rows = preview.json()
                self.assertEqual(
                    (rows["can_reconcile"], rows["replacement"]["id"]), (True, backfill.pk)
                )
                result = self.action(
                    original,
                    "restore",
                    void_id=void_id,
                    decision=decision,
                    replacement_id=backfill.pk,
                    original_version=rows["original"]["version"],
                    replacement_version=rows["replacement"]["version"],
                    client_request_id=str(uuid4()),
                )
                self.assertEqual(result.status_code, 200, result.content)
                self.assertEqual(plan.transactions.count(), 3)
                for order, state in zip((original, backfill), decisions[decision], strict=True):
                    order.refresh_from_db()
                    self.assertEqual(order.status, state)
                independent.refresh_from_db()
                self.assertEqual(
                    (independent.status, independent.installment_slot.slot),
                    ("pending", independent_slot),
                )

    def test_three_places_with_one_release_in_both_booking_orders(self) -> None:
        """Only the third still-pending booking needs the vacancy, regardless of replay order."""
        weeks = [date(2026, 11, n) for n in (9, 16, 23)]
        for ordered in (weeks, list(reversed(weeks))):
            with self.subTest(ordered=ordered):
                plan = self.november_plan(3)
                run_day(date(2026, 11, 2))
                original = plan.transactions.get()
                void_id = self.action(original, "void", occurred_on=date(2026, 11, 3)).json()[
                    "restorable_void_id"
                ]
                for paid in ordered:
                    run_day(paid)
                    debit = plan.transactions.get(trade_date=paid)
                    release = original.status_changes.get(pk=void_id)
                    self.assertEqual(
                        release.replacement_id, debit.pk if paid == ordered[-1] else None
                    )
                self.assertEqual(plan.slots.count(), 3)
                preview = self.action(original, "restore", void_id=void_id).json()
                self.assertEqual(preview["replacement"]["trade_date"], ordered[-1].isoformat())

    def test_later_restore_occupies_its_reserved_place_only_once(self) -> None:
        """The reserved original is itself the later paid occupant; an independent place remains."""
        plan = self.november_plan(2)
        run_day(date(2026, 11, 2))
        original = plan.transactions.get()
        slot = original.installment_slot.slot
        void_id = self.action(original, "void", occurred_on=date(2026, 11, 3)).json()[
            "restorable_void_id"
        ]
        self.assertEqual(
            self.action(original, "restore", occurred_on=self.mon, void_id=void_id).status_code, 200
        )
        run_day(date(2026, 11, 9))
        run_day(self.mon + timedelta(weeks=1))
        original.refresh_from_db()
        backfill = plan.transactions.get(trade_date=date(2026, 11, 9))
        self.assertEqual(original.installment_slot.slot, slot)
        self.assertNotEqual(backfill.installment_slot.slot, slot)
        self.assertEqual(plan.transactions.count(), 2)

    def test_reserved_and_ordinary_places_leave_no_continuous_vacancy(self) -> None:
        """Keep the later replacement and an intermittently occupied independent slot."""
        plan = self.november_plan(2)
        run_day(date(2026, 11, 2))
        original = plan.transactions.get()
        av = self.action(original, "void", occurred_on=date(2026, 11, 3)).json()[
            "restorable_void_id"
        ]
        run_day(self.mon)
        independent = plan.transactions.get(trade_date=self.mon)
        bv = self.action(independent, "void", occurred_on=self.tue).json()["restorable_void_id"]
        later = self.mon + timedelta(weeks=1)
        run_day(later)
        replacement = plan.transactions.get(trade_date=later)
        self.assertEqual(original.status_changes.get(pk=av).replacement_id, replacement.pk)
        run_day(date(2026, 11, 9))
        self.assertFalse(plan.transactions.filter(trade_date=date(2026, 11, 9)).exists())
        final_day = later + timedelta(weeks=1)
        run_day(final_day)
        self.assertEqual(
            self.action(original, "restore", void_id=av).json()["replacement"]["id"], replacement.pk
        )
        self.assertEqual(
            self.action(independent, "restore", void_id=bv).json()["replacement"]["trade_date"],
            final_day.isoformat(),
        )

    def test_switching_count_and_other_end_conditions_preserves_historical_limits(self) -> None:
        """Full and free past periods survive changes between all three end conditions."""
        old_date = SIPPlan.objects.create(
            user=self.user,
            asset=self.asset,
            channel=self.bank,
            start_date=date(2026, 11, 2),
            amount=500,
            frequency="weekly",
            deduction_day=1,
            end_type="by_date",
            end_date=date(2026, 11, 9),
        )
        self.edit_terms(old_date, end_type="unlimited")
        run_day(self.mon)
        self.assertFalse(old_date.transactions.exists())
        for mode in ["unlimited", "by_date"]:
            previously_full = self.november_plan(1)
            run_day(date(2026, 11, 2))
            fields = dict(end_type=mode)
            if mode == "by_date":
                fields["end_date"] = "2027-01-01"
            self.edit_terms(previously_full, **fields)
            run_day(date(2026, 11, 9))
            self.assertEqual(previously_full.transactions.count(), 1)

        for mode in ["unlimited", "by_date"]:
            before = (
                self.november_plan(None)
                if mode == "unlimited"
                else SIPPlan.objects.create(
                    user=self.user,
                    asset=self.asset,
                    channel=self.bank,
                    start_date=date(2026, 11, 2),
                    frequency="weekly",
                    deduction_day=1,
                    amount=500,
                    end_type="by_date",
                    end_date=date(2027, 1, 1),
                )
            )
            run_day(date(2026, 11, 9))
            run_day(self.mon)
            for old in before.transactions.all():
                self.assertEqual(self.action(old, "void", occurred_on=self.wed).status_code, 200)
            self.edit_terms(before, end_type="by_count", end_count=1)
            run_day(date(2026, 11, 2))
            self.assertEqual(
                before.transactions.get(status="pending").trade_date, date(2026, 11, 2)
            )
            run_day(date(2026, 12, 14))
            self.assertEqual(before.transactions.filter(status="pending").count(), 1)

    def test_releases_become_available_on_their_own_dates(self) -> None:
        """A later cancellation cannot supply the earlier scheduled payment."""
        plan = self.november_plan(2)
        originals = []
        for paid, voided in [
            (date(2026, 11, 2), date(2026, 11, 10)),
            (date(2026, 11, 9), date(2026, 11, 17)),
        ]:
            old = self.order(
                "buy", amount=500, source="sip", sip_plan=plan, status="voided", trade_date=paid
            )
            with patch(
                "django.utils.timezone.now",
                return_value=datetime.combine(voided, time(12), SHANGHAI),
            ):
                event = SIPStatusChange.objects.create(
                    transaction=old,
                    previous_status="pending",
                    new_status="voided",
                    quota_slot=uuid4(),
                )
            originals.append((old, event))
        run_day(self.mon)
        run_day(self.mon + timedelta(weeks=1))
        for (old, event), replacement in zip(
            originals,
            plan.transactions.filter(status="pending").order_by("trade_date"),
            strict=True,
        ):
            event.refresh_from_db()
            self.assertEqual(event.replacement_id, replacement.pk)
            self.assertEqual(
                self.action(old, "restore", void_id=event.pk).json()["replacement"]["id"],
                replacement.pk,
            )
