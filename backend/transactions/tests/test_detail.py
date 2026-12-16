"""Exercise owner-scoped corrections against real platform results and ledger replay."""

from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from decimal import Decimal
from threading import Barrier
from typing import Any
from uuid import uuid4

from django.contrib.auth.models import User
from django.db import connections
from django.test import TransactionTestCase
from django.urls import reverse
from rest_framework.test import APIClient

from market_data.models import AssetPrice
from portfolio.domain.ledger import load_ledger
from portfolio.models import Transaction
from portfolio.tests.helpers.confirmation_book import ConfirmationBook
from sips.models import SIPPlan
from snapshots.models import DailySnapshot
from snapshots.settlement import settle_day


class TransactionDetailTests(ConfirmationBook, TransactionTestCase):
    """Update only the owned original application and protect outcomes already registered."""

    def setUp(self) -> None:
        """Use the common hundred-unit book and platform dates."""
        self.seed()

    def detail(self, order: Transaction) -> str:
        """Resolve the same URL used for GET, PATCH and physical deletion."""
        return reverse("portfolio:transaction-detail", args=[order.pk])

    def patch(self, order: Transaction, **data: Any) -> Any:
        """Submit a partial edit through the session-authenticated API."""
        return self.client.patch(self.detail(order), data, content_type="application/json")

    def test_redemption_replaces_its_reservation_and_delete_releases_it(self) -> None:
        """The old 80 units are excluded and a failed overdraft preserves the new 60."""
        order = self.order("sell", shares=80, trade_date=self.tue)
        self.assertEqual(self.holdings(self.fri)[:2], (100, 20))
        edited = self.patch(order, shares=60, notes="核对后").json()
        self.assertEqual(
            (edited["id"], edited["remaining_shares"], edited["notes"]),
            (order.pk, "60.0000", "核对后"),
        )
        self.assertEqual(self.holdings(self.fri)[:2], (100, 40))
        invalid = self.patch(order, shares=101)
        self.assertEqual(
            (invalid.status_code, Decimal(invalid.json()["available_shares"])), (400, 100)
        )
        self.assertEqual(self.holdings(self.fri)[:2], (100, 40))
        other = self.order("sell", shares=30, trade_date=self.wed)
        conflict = self.patch(order, shares=75)
        self.assertEqual(
            (conflict.status_code, int(conflict.json()["transaction_id"])), (409, other.pk)
        )
        self.assertEqual(self.holdings(self.fri)[:2], (100, 10))
        self.assertEqual(self.client.delete(self.detail(order)).status_code, 204)
        self.assertEqual(self.holdings(self.fri)[:2], (100, 70))
        self.assertEqual(self.client.get(self.detail(order)).status_code, 404)
        self.assertEqual(self.client.delete(self.detail(order)).status_code, 404)

    def test_manual_partial_fields_and_exchange_execution(self) -> None:
        """Apply entry validation, preserve fixed identity and explicitly clear unknowns."""
        order = self.order("buy", amount=90, nav=3, shares=30, effective_application_date=self.tue)
        self.asset.currency = "USD"
        self.asset.save()
        for data in (
            {"type": "sell"},
            {"asset_code": "OTHER"},
            {"channel_id": 0},
            {"status": "confirmed"},
            {"fee": 90},
            {"fx_rate": 0},
            {"trade_date": "2099-07-15"},
            {"venue": "exchange"},
        ):
            self.assertEqual(self.patch(order, **data).status_code, 400, data)
        edited = self.patch(
            order,
            amount="100",
            shares=None,
            nav=None,
            fx_rate=7,
            fee=1,
            trade_date=str(self.tue),
            notes="更正",
            effective_application_date=str(self.wed),
        ).json()
        self.assertEqual(
            (edited["amount"], edited["shares"], edited["fx_rate"], edited["status"]),
            ("100.00", None, "7.000000", "pending"),
        )
        self.assertEqual(load_ledger(self.user, self.tue).in_transit, 700)
        self.asset.is_listed = True
        self.asset.save()
        self.assertEqual(self.patch(order, venue="exchange").status_code, 400)
        exchange = self.patch(order, venue="exchange", nav=3).json()
        self.assertEqual(
            (exchange["status"], exchange["shares"], exchange["effective_application_date"]),
            ("confirmed", "33.0000", None),
        )
        self.assertEqual(load_ledger(self.user, self.wed).in_transit, 0)
        self.assertEqual(self.patch(order, shares=33).status_code, 409)
        self.assertEqual(self.client.delete(self.detail(order)).status_code, 409)

    def test_no_write_to_terminal_or_partially_settled_rows(self) -> None:
        """Existing receipts, cancellations, amounts and versions survive rejected requests."""
        sell = self.order("sell", shares=80)
        self.assertEqual(self.post(sell, **self.partial(sell)).status_code, 200)
        failed = self.order("buy", amount=200)
        self.assertEqual(self.post(failed, outcome="failed", failed_on=self.wed).status_code, 200)
        for order in (
            sell,
            failed,
            self.order("buy", amount=10, status="voided"),
            Transaction.objects.get(type="opening_balance"),
        ):
            before = self.client.get(self.detail(order)).json()
            self.assertEqual(self.patch(order, amount=50).status_code, 409)
            self.assertEqual(self.client.delete(self.detail(order)).status_code, 409)
            self.assertEqual(self.client.get(self.detail(order)).json(), before)
        self.assertEqual(self.holdings(self.wed)[:2], (50, 20))
        detail = self.client.get(self.detail(sell)).json()
        self.assertEqual((len(detail["receipts"]), detail["remaining_shares"]), (1, "30.0000"))

    def test_ownership_and_stale_manual_dialog(self) -> None:
        """Browser versions protect a second correction, and another book gets no details."""
        order = self.order("buy", amount=100)
        url = self.detail(order)
        version = self.client.get(url).json()["version"]
        edited = self.patch(order, amount=150).json()
        headers = {"X-Transaction-Version": version}
        result = self.client.patch(
            url, {"amount": 180}, content_type="application/json", headers=headers
        )
        self.assertEqual(result.status_code, 409)
        self.assertEqual(self.client.delete(url, headers=headers).status_code, 409)
        self.assertEqual(self.client.get(url).json()["version"], edited["version"])
        self.client.logout()
        other = User.objects.create_user("separate", email="separate@example.test")
        for owner, expected in ((None, 403), (other, 404)):
            if owner:
                self.client.force_login(owner)
            self.assertEqual(self.client.get(url).status_code, expected)
            self.assertEqual(self.patch(order, amount=50).status_code, expected)
            self.assertEqual(self.client.delete(url).status_code, expected)
        order.refresh_from_db()
        self.assertEqual(order.amount, 150)

    def test_sip_corrects_only_this_payment_and_rebuilds_from_debit_date(self) -> None:
        """Correct 500 to 300 in place; verify both settled accounting and the following period."""
        plan = SIPPlan.objects.create(
            user=self.user,
            asset=self.asset,
            channel=self.bank,
            amount=500,
            frequency="weekly",
            deduction_day=1,
            start_date=self.mon,
            end_type="by_count",
            end_count=8,
        )
        create = reverse("portfolio:transaction-create")
        payment = dict(
            type="buy",
            venue="otc",
            trade_date=str(self.mon),
            asset_code=self.asset.code,
            channel_id=self.bank.pk,
            sip_plan_id=plan.pk,
            amount="500.00",
            fee="2.00",
            client_request_id=str(uuid4()),
        )
        original = self.client.post(create, payment, content_type="application/json").json()
        order = Transaction.objects.get(pk=original["id"])
        for extra in (
            {"trade_date": str(self.tue)},
            {"sip_plan_id": plan.pk},
            {"fee": 2},
            {"notes": ""},
            {"effective_application_date": str(self.tue)},
            {"source": "sip"},
        ):
            self.assertEqual(self.patch(order, amount=300, **extra).status_code, 400)
        for amount in (0, 2, -1, None, "300.001"):
            self.assertEqual(self.patch(order, amount=amount).status_code, 400)
        self.assertEqual(self.client.delete(self.detail(order)).status_code, 409)
        order.refresh_from_db()
        self.assertEqual((order.amount, order.trade_date), (500, self.mon))
        for day in (self.mon, self.tue):
            AssetPrice.objects.create(asset=self.asset, kind="nav", date=day, price=10)
        settle_day(self.user, self.mon)
        updated = self.patch(order, amount=300).json()
        self.assertEqual(
            (
                updated["id"],
                updated["sip_plan_id"],
                updated["trade_date"],
                updated["shares"],
                updated["nav"],
            ),
            (order.pk, plan.pk, str(self.mon), None, None),
        )
        self.assertEqual(self.patch(order, amount="300.00").json()["version"], updated["version"])
        self.assertEqual(
            self.client.post(create, payment, content_type="application/json").json()["amount"],
            "300.00",
        )
        duplicate = self.client.post(
            create, payment | {"client_request_id": str(uuid4())}, content_type="application/json"
        )
        self.assertEqual(duplicate.status_code, 409)
        self.assertEqual(plan.transactions.count(), 1)
        plans = reverse("sips:plan-list")
        progress = self.client.get(plans).json()["results"][0]
        self.assertEqual(
            (
                progress["pending_count"],
                progress["confirmed_count"],
                progress["total_invested"],
                progress["amount"],
            ),
            (1, 0, "0.00", "500.00"),
        )
        self.assertEqual(load_ledger(self.user, self.tue).in_transit, 300)
        snap = DailySnapshot.objects.get(user=self.user, date=self.mon)
        self.assertEqual(snap.in_transit, 500)
        interval = {"from_date": str(self.mon), "to_date": str(self.mon)}
        self.assertEqual(updated["recalculate_ranges"], [interval])
        self.assertEqual(
            self.client.post(
                reverse("snapshots:recalculate"), interval, content_type="application/json"
            ).status_code,
            200,
        )
        snap.refresh_from_db()
        self.assertEqual((snap.net_inflow, snap.in_transit), (300, 300))
        confirmed = self.post(order, shares="29.8", nav=10, confirm_date=self.tue).json()
        self.assertEqual(confirmed["confirmed_amount"], "300.00")
        self.assertEqual(load_ledger(self.user, self.tue).in_transit, 0)
        settle_day(self.user, self.tue)
        self.assertEqual(
            DailySnapshot.objects.get(user=self.user, date=self.tue).remaining_cost, 1300
        )
        progress = self.client.get(plans).json()["results"][0]
        self.assertEqual(
            (progress["pending_count"], progress["confirmed_count"], progress["total_invested"]),
            (0, 1, "300.00"),
        )
        next_debit = payment | {
            "amount": progress["amount"],
            "trade_date": str(self.mon + timedelta(weeks=1)),
            "client_request_id": str(uuid4()),
        }
        following = self.client.post(create, next_debit, content_type="application/json").json()
        self.assertEqual((following["amount"], following["status"]), ("500.00", "pending"))
        self.assertEqual(
            list(plan.transactions.order_by("trade_date").values_list("amount", flat=True)),
            [300, 500],
        )

    def test_failure_after_edit_requires_current_review_then_replays_accepted_failure(self) -> None:
        """An old refund or unit release cannot be confirmed by a stale browser."""
        for order, changes in (
            (self.order("buy", amount=500, source="sip"), {"amount": 300}),
            (self.order("sell", shares=80), {"shares": 60}),
        ):
            with self.subTest(kind=order.type):
                original = self.client.get(self.detail(order)).json()
                edited = self.patch(order, **changes).json()
                failure = dict(outcome="failed", failed_on=self.tue)
                self.assertEqual(
                    self.post(order, **failure, version=original["version"]).status_code, 409
                )
                self.assertEqual(self.client.get(self.detail(order)).json()["status"], "pending")
                reviewed = dict(**failure, version=edited["version"])
                posted = self.post(order, **reviewed).json()
                self.assertEqual(posted["status"], "failed")
                self.assertEqual(self.post(order, **reviewed).json(), posted)
                if order.type == "buy":
                    self.assertEqual(posted["refund_amount"], "300.00")
                else:
                    self.assertEqual(posted["shares"], "60.0000")
                    self.assertEqual(self.holdings(self.tue)[:2], (100, 100))

    def test_delete_receipt_suggests_only_affected_snapshots_and_recalculation_is_manual(
        self,
    ) -> None:
        """Opt in to the actual deletion receipt; 204 remains the default for existing clients."""
        self.order("buy", amount=300, trade_date=self.tue)
        manual = self.order("buy", amount=250, trade_date=self.tue)
        for day in (self.mon, self.tue, self.wed):
            settle_day(self.user, day)
        self.assertEqual(self.patch(manual, notes="已核实").json()["recalculate_ranges"], [])
        headers = {"Prefer": "return=representation"}
        deleted = self.client.delete(self.detail(manual), headers=headers)
        self.assertEqual(
            (deleted.status_code, deleted["Preference-Applied"]), (200, "return=representation")
        )
        interval = {"from_date": str(self.tue), "to_date": str(self.wed)}
        self.assertEqual(
            deleted.json(),
            {"id": manual.pk, "trade_date": str(self.tue), "recalculate_ranges": [interval]},
        )
        snap = DailySnapshot.objects.get(user=self.user, date=self.tue)
        self.assertEqual((snap.in_transit, load_ledger(self.user, self.tue).in_transit), (550, 300))
        self.assertEqual(
            self.client.post(
                reverse("snapshots:recalculate"), interval, content_type="application/json"
            ).status_code,
            200,
        )
        snap.refresh_from_db()
        self.assertEqual((snap.in_transit, snap.net_inflow), (300, 300))
        for order in (
            self.order("sell", shares=30, trade_date=self.tue),
            self.order("buy", amount=125, trade_date=self.fri),
        ):
            receipt = self.client.delete(self.detail(order), headers=headers)
            self.assertEqual((receipt.status_code, receipt.json()["recalculate_ranges"]), (200, []))

    def test_competing_correction_and_confirmation_recheck_the_reviewed_debit(self) -> None:
        """Two committed connections cannot both consume or revise the same reviewed amount."""
        plan = SIPPlan.objects.create(
            user=self.user,
            asset=self.asset,
            channel=self.bank,
            amount=500,
            start_date=self.mon,
            frequency="weekly",
            deduction_day=1,
        )
        order = self.order("buy", amount=500, source="sip", sip_plan=plan)
        version = self.client.get(self.detail(order)).json()["version"]
        start = Barrier(2)

        def write(action: str) -> int:
            client = APIClient()
            client.force_authenticate(self.user)
            try:
                start.wait(timeout=5)
                if action == "edit":
                    return client.patch(
                        self.detail(order),
                        {"amount": 300},
                        format="json",
                        HTTP_X_TRANSACTION_VERSION=version,
                    ).status_code
                return client.post(
                    self.url(order),
                    dict(confirm_date=self.tue, shares=50, nav=10, version=version),
                    format="json",
                ).status_code
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=2) as workers:
            statuses = list(workers.map(write, ("edit", "confirm")))
        self.assertCountEqual(statuses, [200, 409])
        order.refresh_from_db()
        self.assertIn(
            (order.amount, order.confirmed_amount, order.status),
            [(300, None, "pending"), (500, 500, "confirmed")],
        )
