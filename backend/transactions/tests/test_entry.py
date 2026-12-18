"""Integration tests for posting dated investments against a PostgreSQL ledger."""

from concurrent.futures import Future, ThreadPoolExecutor
from datetime import date, time
from decimal import Decimal
from threading import Barrier
from time import monotonic, sleep
from typing import Any
from unittest.mock import patch
from uuid import uuid4

from django.contrib.auth.models import User
from django.db import IntegrityError, connection, connections, transaction
from django.test import TestCase, TransactionTestCase
from django.urls import reverse
from rest_framework.test import APIClient

from channels.models import UserChannel
from core.tests.clients import open_page
from market_data.models import Asset, AssetRule, FxRate
from sips.models import SIPPlan
from snapshots.settlement import settle_day
from transactions.domain.ledger import load_ledger
from transactions.models import Transaction, TransactionStatusChange


class TransactionEntryTests(TestCase):
    """Verify the public endpoint against the same positions, cash flows and plans users see."""

    def setUp(self) -> None:
        """Create two books and a listed fund traded in both venues."""
        self.user = User.objects.create_user("entry", email="entry@example.invalid")
        self.channel = UserChannel.objects.create(user=self.user, name="bank")
        self.asset = Asset.objects.create(code="LOF", name="LOF", type="index", is_listed=True)
        self.day = date(2026, 9, 7)
        open_page(self.client, self.user)
        self.url = reverse("transactions:list")

    def post(self, kind: str, **fields: Any) -> Any:
        """Send a real JSON payload through the routed view."""
        data = dict(
            asset_code="LOF",
            channel_id=self.channel.pk,
            venue="otc",
            trade_date=str(self.day),
            type=kind,
        )
        data.update(fields)
        return self.client.post(self.url, data, content_type="application/json")

    def test_database_requires_actual_settlement_values(self) -> None:
        """Direct writes may not invent subscriptions or leave a settled sale without net cash."""
        confirmed = dict(
            user=self.user,
            asset=self.asset,
            channel=self.channel,
            venue="otc",
            type="buy",
            status="confirmed",
            shares=10,
            trade_date=self.day,
            amount=100,
            confirm_date=self.day,
            confirmed_amount=100,
        )
        invalid_results: list[dict[str, Any]] = [
            dict(confirmed_amount=None),
            dict(confirmed_amount=0),
            dict(confirmed_amount=101),
            dict(confirm_date=None),
            dict(venue="exchange"),
            dict(status="pending"),
            dict(status="pending", confirm_date=None),
            dict(type="sell", fee=0, confirmed_amount=None),
            dict(type="sell", venue="exchange", fee=1, confirmed_amount=None, confirm_date=None),
        ]
        for invalid in invalid_results:
            with (
                self.subTest(invalid=invalid),
                self.assertRaises(IntegrityError),
                transaction.atomic(),
            ):
                Transaction.objects.create(**(confirmed | invalid))

    def test_otc_redemption_must_have_matching_receipts(self) -> None:
        """Neither side of a fill can be removed or changed in isolation."""
        self.post("opening_balance", amount=100, shares=10)
        sale_id = self.post("sell", shares=5).json()["id"]
        sale = Transaction.objects.filter(pk=sale_id)

        def check_receipts() -> None:
            with connection.cursor() as cursor:
                cursor.execute(
                    "SET CONSTRAINTS redemption_matches_receipts, "
                    "receipt_matches_redemption IMMEDIATE"
                )

        with self.assertRaisesMessage(IntegrityError, "execution receipts"), transaction.atomic():
            sale.update(
                status="confirmed", confirm_date=self.day, amount=50, fee=1, net_proceeds=49
            )
            check_receipts()
        response = self.client.post(
            reverse("transactions:confirm", args=[sale_id]),
            {"confirm_date": self.day, "nav": 10, "fee": 1},
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 200, response.content)
        receipts = sale.get().receipts
        with self.assertRaises(IntegrityError), transaction.atomic():
            receipts.update(net_proceeds=None)
        with self.assertRaisesMessage(IntegrityError, "execution receipts"), transaction.atomic():
            receipts.all().delete()
            check_receipts()
        with self.assertRaisesMessage(IntegrityError, "execution receipts"), transaction.atomic():
            receipts.update(amount=51)
            check_receipts()
        for field in ("amount", "net_proceeds", "fee", "nav"):
            with (
                self.subTest(field=field),
                self.assertRaisesMessage(IntegrityError, "execution receipts"),
                transaction.atomic(),
            ):
                sale.update(**{field: 100})
                check_receipts()
        check_receipts()
        self.assertEqual(receipts.get().net_proceeds, 49)

    def test_opening_buy_sell_exchange_and_idempotency(self) -> None:
        """Currency conversion and round trips preserve paid costs and net sale proceeds."""
        self.asset.currency = "USD"
        self.asset.save()
        FxRate.objects.create(date=self.day, base="USD", quote="CNY", rate=7)
        query = self.client.get(
            reverse("transactions:entry-rate"), {"currency": "USD", "trade_date": str(self.day)}
        )
        self.assertEqual(query.json()["fx_rate"], "7.000000")
        self.assertIsNone(
            self.client.get(
                reverse("transactions:entry-rate"), {"currency": "USD", "trade_date": "2026-09-06"}
            ).json()["fx_rate"]
        )
        self.assertEqual(self.post("opening_balance", amount="1000", shares="100").status_code, 400)
        seed = dict(amount="1000", shares="100", realized_gain="-9", fx_rate="7.1")
        same = str(uuid4())
        opened = self.post("opening_balance", client_request_id=same, **seed)
        self.assertEqual(opened.status_code, 201, opened.content)
        self.assertEqual(opened.json()["realized_gain"], "-9.00")
        self.assertEqual(self.post("opening_balance", **seed).status_code, 409)
        self.assertEqual(self.post("opening_balance", venue="exchange", **seed).status_code, 201)
        self.assertEqual(
            self.post("opening_balance", client_request_id=same, **seed).status_code, 200
        )
        bought = self.post("buy", venue="exchange", shares="10", fee="2", nav="10", fx_rate="7")
        self.assertEqual(
            (bought.status_code, bought.json()["status"], bought.json()["amount"]),
            (201, "confirmed", "102.00"),
        )
        sold = self.post("sell", venue="exchange", amount="50", fee="2", nav="10", fx_rate="7")
        self.assertEqual(
            (sold.status_code, sold.json()["shares"], sold.json()["net_proceeds"]),
            (201, "5.0000", "48.00"),
        )
        self.assertEqual(load_ledger(self.user, self.day).net_inflow, Decimal("378"))
        self.assertEqual(
            self.post(
                "sell", venue="exchange", amount="50", nav="10", shares="7", fx_rate="7"
            ).status_code,
            400,
        )

    def test_otc_payment_date_and_expected_settlement(self) -> None:
        """Only actual submission evidence moves T; payments enter transit in full."""
        AssetRule.objects.create(
            asset=self.asset, effective_from=self.day, cutoff_time=time(15), announcement="test"
        )
        row = self.post("buy", amount="1000", fee="5", notes=None)
        self.assertEqual(row.status_code, 201, row.content)
        data = row.json()
        self.assertEqual(data["notes"], "")
        self.assertEqual(
            (
                data["status"],
                data["fee"],
                data["shares"],
                data["nav"],
                data["effective_application_date"],
                data["expected_confirm_date"],
            ),
            ("pending", "5.00", None, None, None, None),
        )
        self.assertEqual(load_ledger(self.user, self.day).in_transit, 1000)
        for submitted, override, expected in [
            ("2026-09-11T14:59:00+08:00", None, "2026-09-11"),
            ("2026-09-11T15:01:00+08:00", None, "2026-09-14"),
            ("2026-09-12T10:00:00+08:00", None, "2026-09-14"),
            ("2026-09-11T15:01:00+08:00", "2026-09-11", "2026-09-11"),
        ]:
            with self.subTest(submitted=submitted, override=override):
                posted = self.post(
                    "buy", amount="100", submitted_at=submitted, effective_application_date=override
                )
                self.assertEqual(posted.json()["effective_application_date"], expected)
                self.assertIsNotNone(posted.json()["expected_confirm_date"])

    def test_redemption_reserves_and_checks_every_later_event(self) -> None:
        """A subsequent purchase never masks a shortage at the earlier redemption."""
        self.post("opening_balance", amount="1000", shares=100)
        old = self.post("sell", shares=80, trade_date="2026-09-09")
        self.assertEqual(old.status_code, 201, old.content)
        self.assertEqual(
            (old.json()["amount"], old.json()["nav"], old.json()["fee"]), (None, None, None)
        )
        self.post("reinvest_dividend", amount=1000, shares=100, nav=10, trade_date="2026-09-11")
        late = self.post("sell", shares=21, trade_date="2026-09-08")
        self.assertEqual(late.status_code, 409)
        self.assertIn("2026-09-09", late.json()["detail"])
        self.assertEqual(Decimal(late.json()["shortfall"]), 1)
        now = self.post("sell", shares=21, trade_date="2026-09-09")
        self.assertEqual(
            (now.status_code, Decimal(now.json()["available_shares"])), (400, Decimal(20))
        )
        self.assertEqual(Transaction.objects.filter(type="sell").count(), 1)

    def test_backfill_preserves_existing_dividend_and_adjustment_entitlement(self) -> None:
        """An earlier sale or consolidation may leave zero units for a later corporate action."""
        self.post("opening_balance", amount=1000, shares=100, venue="exchange")
        for kind, fields, reduction in (
            ("share_adjustment", {"shares": -80}, 20),
            ("share_adjustment", {"shares": 2}, 100),
            ("cash_dividend", {"amount": 10}, 100),
            ("reinvest_dividend", {"amount": 20, "shares": 2, "nav": 10}, 100),
        ):
            with self.subTest(kind=kind, fields=fields):
                original = self.post(kind, trade_date="2026-09-09", venue="exchange", **fields)
                self.assertEqual(original.status_code, 201)
                earlier = self.post(
                    "sell", trade_date="2026-09-08", venue="exchange", shares=reduction, nav=10
                )
                self.assertEqual(earlier.status_code, 409)
                self.assertEqual(int(earlier.json()["transaction_id"]), original.json()["id"])
                self.assertEqual(earlier.json()["trade_date"], "2026-09-09")
                self.assertGreater(Decimal(earlier.json()["shortfall"]), 0)
                self.assertFalse(Transaction.objects.filter(type="sell").exists())
                if kind == "share_adjustment" and fields["shares"] < 0:
                    merged = self.post(
                        "share_adjustment",
                        trade_date="2026-09-08",
                        venue="exchange",
                        shares=-reduction,
                    )
                    self.assertEqual(merged.status_code, 409)
                Transaction.objects.filter(pk=original.json()["id"]).delete()

    def test_only_trades_can_record_nonzero_fees(self) -> None:
        """Corporate actions and starting cost imports have no separate fee posting."""
        self.post("opening_balance", amount=1000, shares=100, fee=0)
        cases: dict[str, dict[str, int]] = {
            "opening_balance": {"amount": 100, "shares": 10},
            "cash_dividend": {"amount": 10},
            "reinvest_dividend": {"amount": 10, "shares": 1, "nav": 10},
            "share_adjustment": {"shares": 10},
        }
        for kind, fields in cases.items():
            with self.subTest(kind=kind):
                response = self.post(kind, fee=2, **fields)
                self.assertEqual(response.status_code, 400)
                self.assertIn("fee", response.json())
        self.assertEqual(Transaction.objects.count(), 1)
        self.assertEqual(self.post("cash_dividend", amount=10, fee=None).json()["fee"], "0.00")
        self.assertEqual(self.post("buy", amount=10, fee=1).json()["fee"], "1.00")
        self.assertEqual(self.post("sell", shares=2, fee=1).json()["fee"], "1.00")

    def test_same_day_failed_application_still_needed_units_at_submission(self) -> None:
        """A same-day release cannot hide the original reservation from a historical backfill."""
        self.post("opening_balance", amount=1000, shares=100)
        sale = self.post("sell", shares=80, trade_date="2026-09-09").json()
        Transaction.objects.filter(pk=sale["id"]).update(
            status="failed", failed_on="2026-09-09", amount=0, fee=0, net_proceeds=0
        )
        result = self.post("share_adjustment", shares=-40, trade_date="2026-09-08")
        self.assertEqual(result.status_code, 409)
        self.assertEqual(int(result.json()["transaction_id"]), sale["id"])
        self.assertEqual(Decimal(result.json()["shortfall"]), 20)
        self.assertEqual(Transaction.objects.count(), 2)

    def test_idempotency_precedes_mutable_listing_rules(self) -> None:
        """A delisted asset can still replay its original printed exchange trade."""
        payload = dict(venue="exchange", shares="1.005", nav=1, client_request_id=str(uuid4()))
        first = self.post("buy", **payload)
        self.assertEqual(first.json()["amount"], "1.01")
        self.asset.is_listed = False
        self.asset.save()
        retry = self.post("buy", **payload)
        self.assertEqual((retry.status_code, retry.json()["id"]), (200, first.json()["id"]))
        self.assertEqual(
            self.post("buy", **dict(payload, client_request_id=str(uuid4()))).status_code, 400
        )
        self.assertEqual(Transaction.objects.count(), 1)

    def test_recalculation_batches_cover_calendar_days_without_snapshots(self) -> None:
        """A posting predating every close still gets contiguous ranges up to the cutoff."""
        last = date(2026, 9, 14)
        self.enterContext(patch("snapshots.ranges.rebuild_through", return_value=last))
        old = self.post("buy", venue="exchange", nav=10, shares=1, trade_date="2024-09-01")
        expected = [
            {"from_date": "2024-09-01", "to_date": "2025-08-31"},
            {"from_date": "2025-09-01", "to_date": "2026-08-31"},
            {"from_date": "2026-09-01", "to_date": "2026-09-14"},
        ]
        self.assertEqual(old.json()["recalculate_ranges"], expected)
        self.assertFalse(self.user.snapshots.exists())
        settle_day(self.user, last)
        first = date(2024, 9, 2)
        settle_day(self.user, first)
        settle_day(self.user, date(2025, 9, 1))
        settle_day(self.user, date(2025, 9, 2))
        result = self.post("buy", amount=10, trade_date="2024-09-01")
        self.assertEqual(result.json()["recalculate_ranges"], expected)
        self.assertEqual(self.user.snapshots.count(), 4)
        self.assertEqual(self.user.snapshots.get(date=last).in_transit, 0)

    def test_sip_backfill_uses_filtered_owner_plan_and_retains_void_history(self) -> None:
        """Retries preserve an original payment even after it was voided."""
        plan = SIPPlan.objects.create(
            user=self.user,
            asset=self.asset,
            channel=self.channel,
            amount=500,
            frequency="daily",
            start_date=self.day,
            status="paused",
            end_type="by_count",
            end_count=2,
        )
        self.channel.is_archived = True
        self.channel.save()
        payload = dict(sip_plan_id=plan.pk, amount=300, client_request_id=str(uuid4()))
        res = self.post("buy", **payload)
        self.assertEqual(res.status_code, 201, res.content)
        data = res.json()
        self.assertEqual(
            (data["source"], data["sip_plan_id"], data["amount"], data["status"]),
            ("sip", plan.pk, "300.00", "pending"),
        )
        plans = self.client.get(
            reverse("sips:plan-list"),
            {"asset_code": self.asset.code, "channel_id": str(self.channel.pk)},
        ).json()["results"]
        self.assertEqual((plans[0]["pending_count"], plans[0]["total_invested"]), (1, "0.00"))
        order = Transaction.objects.get(pk=data["id"])
        order.status = "voided"
        order.save()
        TransactionStatusChange.objects.create(
            transaction=order, previous_status="pending", new_status="voided"
        )
        new_key = dict(payload, client_request_id=str(uuid4()))
        conflict = self.post("buy", **new_key)
        self.assertEqual((conflict.status_code, conflict.json()["action"]), (409, "restore"))
        self.assertEqual(int(conflict.json()["transaction_id"]), order.pk)
        redo = self.post("buy", **payload)
        self.assertEqual((redo.status_code, redo.json()["id"]), (200, order.pk))
        other = User.objects.create_user("outside", email="outside@example.invalid")
        channel = UserChannel.objects.create(user=other, name="bank")
        open_page(self.client, other)
        self.assertEqual(self.post("buy", **payload).status_code, 400)
        self.assertEqual(self.post("buy", **payload, channel_id=channel.pk).status_code, 400)
        self.assertEqual(Transaction.objects.count(), 1)

    def test_type_and_ownership_rejections_write_nothing(self) -> None:
        """Out-of-scope legs and invalid fields fail atomically."""
        stranger = User.objects.create_user("stranger", email="stranger@example.invalid")
        other_channel = UserChannel.objects.create(user=stranger, name="other")
        cases: list[tuple[str, dict[str, Any]]] = [
            ("transfer_out", {}),
            ("transfer_in", {}),
            ("buy", {"channel_id": other_channel.pk, "amount": 5}),
            ("buy", {"amount": "10", "realized_gain": 2}),
            ("buy", {"amount": "5", "fee": "6"}),
            ("buy", {"amount": "10", "status": "confirmed"}),
            ("buy", {"amount": "10", "trade_date": "2999-01-01"}),
            ("buy", {"amount": "10", "fx_rate": "2"}),
            ("buy", {"nav": "99999999.9999", "shares": "99999999999999", "venue": "exchange"}),
            ("sell", {"amount": "2"}),
            ("sell", {"shares": 1, "sip_plan_id": 1}),
            ("cash_dividend", {"amount": 10}),
            ("share_adjustment", {"shares": 10}),
            ("opening_balance", {"amount": 5, "shares": 1, "nav": 5}),
        ]
        for kind, fields in cases:
            with self.subTest(kind=kind, fields=fields):
                self.assertEqual(self.post(kind, **fields).status_code, 400)
        self.assertFalse(Transaction.objects.exists())


class ConcurrentEntryTests(TransactionTestCase):
    """Separate PostgreSQL connections compete for one book, including identical retries."""

    def test_delete_channel_racing_its_first_purchase(self) -> None:
        """Observe both lock orders and check that the losing caller gets a business response."""
        user = User.objects.create_user("deleting", email="deleting@example.invalid")
        asset = Asset.objects.create(code="RACE", type="index")

        def send(method: str, channel_id: int) -> int:
            client = APIClient()
            open_page(client, user)
            if method == "delete":
                return client.delete(
                    reverse("channels:channel-detail", args=[channel_id])
                ).status_code
            return client.post(
                reverse("transactions:list"),
                {
                    "type": "buy",
                    "asset_code": asset.code,
                    "channel_id": channel_id,
                    "venue": "otc",
                    "trade_date": "2026-09-07",
                    "amount": "100",
                },
                format="json",
            ).status_code

        def compete(method: str, channel_id: int, pid: Future[int]) -> int:
            try:
                with connection.cursor() as cursor:
                    cursor.execute("SELECT pg_backend_pid()")
                    pid.set_result(cursor.fetchone()[0])
                return send(method, channel_id)
            finally:
                connections.close_all()

        for first, second, expected in (
            ("delete", "buy", (204, 400)),
            ("buy", "delete", (201, 409)),
        ):
            with self.subTest(first=first), ThreadPoolExecutor(max_workers=1) as worker:
                channel = UserChannel.objects.create(user=user, name="bank")
                with transaction.atomic(), connection.cursor() as cursor:
                    first_status = send(first, channel.pk)
                    pid: Future[int] = Future()
                    pending = worker.submit(compete, second, channel.pk, pid)
                    waiting_pid = pid.result(timeout=5)
                    deadline = monotonic() + 5
                    while True:
                        cursor.execute(
                            "SELECT pg_backend_pid() = ANY(pg_blocking_pids(%s))", [waiting_pid]
                        )
                        if cursor.fetchone()[0]:
                            break
                        self.assertFalse(
                            pending.done(), "Competing request did not wait for the book"
                        )
                        self.assertLess(
                            monotonic(), deadline, "PostgreSQL did not report a lock wait"
                        )
                        sleep(0.01)
                self.assertEqual((first_status, pending.result(timeout=5)), expected)
                self.assertEqual(
                    Transaction.objects.filter(channel_id=channel.pk).exists(), first == "buy"
                )

    def test_parallel_redemptions(self) -> None:
        """Only one competing 80-unit reservation succeeds, while a retry returns the original."""
        user = User.objects.create_user("parallel", email="parallel@example.invalid")
        channel = UserChannel.objects.create(user=user, name="bank")
        asset = Asset.objects.create(code="A", type="index")
        base = dict(
            type="sell",
            trade_date="2026-09-08",
            venue="otc",
            asset_code=asset.code,
            channel_id=channel.pk,
            shares=80,
        )
        for repeat in [False, True]:
            with self.subTest(repeat=repeat):
                Transaction.objects.filter(user=user).delete()
                Transaction.objects.create(
                    user=user,
                    asset=asset,
                    channel=channel,
                    venue="otc",
                    trade_date="2026-09-07",
                    shares=100,
                    amount=1000,
                    type="opening_balance",
                    status="confirmed",
                )
                barrier = Barrier(2)
                keys = [str(uuid4()), str(uuid4())]
                if repeat:
                    keys[1] = keys[0]

                def send(key: str, start: Barrier = barrier) -> tuple[int, int, dict[str, Any]]:
                    try:
                        client = APIClient()
                        open_page(client, User.objects.get(pk=user.pk))
                        with connection.cursor() as cursor:
                            cursor.execute("SELECT pg_backend_pid()")
                            pid = cursor.fetchone()[0]
                        start.wait(timeout=10)
                        res = client.post(
                            reverse("transactions:list"),
                            dict(base, client_request_id=key),
                            format="json",
                        )
                        return pid, res.status_code, res.json()
                    finally:
                        connections.close_all()

                with ThreadPoolExecutor(max_workers=2) as pool:
                    results = list(pool.map(send, keys))
                self.assertNotEqual(results[0][0], results[1][0])
                by_status = {status: body for _, status, body in results}
                self.assertEqual(sorted(by_status), [200, 201] if repeat else [201, 400])
                if repeat:
                    self.assertEqual(by_status[200]["id"], by_status[201]["id"])
                else:
                    self.assertEqual(Decimal(by_status[400]["available_shares"]), 20)
                self.assertEqual(Transaction.objects.filter(user=user, type="sell").count(), 1)
