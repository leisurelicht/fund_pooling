"""Transfer creation through the routed ledger API and competing PostgreSQL writes."""

from concurrent.futures import Future, ThreadPoolExecutor
from datetime import date
from decimal import Decimal
from time import monotonic, sleep
from typing import Any
from uuid import uuid4

from django.contrib.auth.models import User
from django.db import IntegrityError, connection, connections, transaction
from django.test import TestCase, TransactionTestCase
from django.urls import reverse
from rest_framework.test import APIClient

from channels.models import UserChannel
from core.tests.clients import open_page
from market_data.models import Asset, FxRate
from transactions.domain.balances import replay_balances
from transactions.domain.ledger import load_ledger
from transactions.models import Transaction

TRANSFER = "/api/transactions/transfer/"
ENTRY = "/api/transactions/"
DAY = date(2026, 9, 8)


class TransferTests(TestCase):
    """Verify accounting facts, history, isolation and paired reversal at the API boundary."""

    def setUp(self) -> None:
        """Start from a confirmed 100-unit position bought for 1,000 in original currency."""
        self.user = User.objects.create_user("transfer", email="transfer@example.invalid")
        self.source = UserChannel.objects.create(user=self.user, name="bank")
        self.target = UserChannel.objects.create(user=self.user, name="broker")
        self.asset = Asset.objects.create(code="LOF", type="index", is_listed=True)
        self.opening = Transaction.objects.create(
            user=self.user,
            channel=self.source,
            asset=self.asset,
            venue="otc",
            type="opening_balance",
            status="confirmed",
            shares=100,
            amount=1000,
            trade_date=DAY,
        )
        open_page(self.client, self.user)
        self.payload = dict(
            asset_code=self.asset.code,
            from_channel_id=self.source.pk,
            from_venue="otc",
            to_channel_id=self.target.pk,
            to_venue="exchange",
            shares="50",
            trade_date="2026-09-10",
        )

    def test_database_rejects_invalid_transfer_legs(self) -> None:
        """Forbid unsigned outgoing legs, orphan groups and duplicate destinations."""
        values = dict(
            user=self.user,
            asset=self.asset,
            channel=self.source,
            venue="otc",
            trade_date=DAY,
            amount=10,
            status="confirmed",
            transfer_group=uuid4(),
        )
        for invalid in [
            dict(type="transfer_out", shares=1),
            dict(type="transfer_in", shares=-1),
            dict(type="transfer_out", shares=-1, transfer_group=None),
            dict(type="transfer_in", shares=1, fee=1),
            dict(type="share_adjustment", shares=1),
        ]:
            with (
                self.subTest(invalid=invalid),
                self.assertRaises(IntegrityError),
                transaction.atomic(),
            ):
                Transaction.objects.create(**(values | invalid))
        with self.assertRaises(IntegrityError), transaction.atomic():
            Transaction.objects.create(**values, type="transfer_out", shares=-1)
            Transaction.objects.create(**values, type="transfer_out", shares=-1)

    def test_database_checks_both_sides_at_commit(self) -> None:
        """Force the deferred constraint after each direct mutation, rolling back the savepoint."""
        legs = self.move().json()
        outgoing = Transaction.objects.filter(pk=legs[0]["id"])
        mismatches: list[dict[str, Any]] = [
            dict(shares=-1),
            dict(status="voided"),
            dict(amount=1),
            dict(fx_rate=2),
            dict(trade_date=DAY),
            dict(channel=self.target, venue="exchange"),
            dict(transfer_group=uuid4()),
            dict(user=User.objects.create_user("wrong-owner", email="wrong@example.test")),
        ]
        for invalid in mismatches:
            with (
                self.subTest(invalid=invalid),
                self.assertRaisesMessage(IntegrityError, "two matching legs"),
                transaction.atomic(),
            ):
                outgoing.update(**invalid)
                with connection.cursor() as cursor:
                    cursor.execute("SET CONSTRAINTS complete_transfer_pair IMMEDIATE")
        with self.assertRaisesMessage(IntegrityError, "two matching legs"), transaction.atomic():
            outgoing.delete()
            with connection.cursor() as cursor:
                cursor.execute("SET CONSTRAINTS complete_transfer_pair IMMEDIATE")
        self.assertEqual(
            Transaction.objects.filter(transfer_group=legs[0]["transfer_group"]).count(), 2
        )
        Transaction.objects.filter(transfer_group=legs[0]["transfer_group"]).delete()
        with connection.cursor() as cursor:
            cursor.execute("SET CONSTRAINTS complete_transfer_pair IMMEDIATE")

    def move(self, **fields: Any) -> Any:
        """Post caller-selected differences from the default transfer."""
        return self.client.post(TRANSFER, self.payload | fields, content_type="application/json")

    def test_recorded_and_replayed_costs(self) -> None:
        """Earlier buys update both derived legs, downstream sales and unchanged original facts."""
        key = str(uuid4())
        response = self.move(client_request_id=key, fee="2")
        self.assertEqual(response.status_code, 201, response.content)
        out, incoming = response.json()
        self.assertEqual((out["type"], incoming["type"]), ("transfer_out", "transfer_in"))
        self.assertEqual((out["shares"], incoming["shares"]), ("-50.0000", "50.0000"))
        self.assertEqual((out["fee"], incoming["fee"]), ("2.00", "0.00"))
        self.assertEqual(out["transfer_group"], incoming["transfer_group"])
        for leg in (out, incoming):
            self.assertEqual(
                (leg["status"], leg["fx_rate"], leg["amount"]), ("confirmed", "1.000000", "500.00")
            )
            self.assertEqual(str(Transaction.objects.get(pk=leg["id"]).client_request_id), key)
        self.assertEqual(self.move(client_request_id=key).json(), [out, incoming])
        buy = self.client.post(
            ENTRY,
            dict(
                type="buy",
                asset_code="LOF",
                channel_id=self.source.pk,
                venue="otc",
                amount="2000",
                trade_date="2026-09-09",
            ),
            content_type="application/json",
        ).json()
        confirm = self.client.post(
            reverse("transactions:confirm", args=[buy["id"]]),
            dict(
                confirm_date="2026-09-09",
                effective_application_date="2026-09-09",
                confirmed_amount="2000",
                nav="20",
                shares="100",
            ),
            content_type="application/json",
        )
        self.assertEqual(confirm.status_code, 200, confirm.content)
        ledger = load_ledger(self.user, date(2026, 9, 10))
        balances = replay_balances(ledger)
        self.assertEqual(balances[self.asset.pk, self.source.pk, "otc"].cost, 2250)
        self.assertEqual(balances[self.asset.pk, self.target.pk, "exchange"].cost, 750)
        self.assertEqual(ledger.transfer_fee, 2)
        for row in self.client.get(ENTRY, {"type": "transfer"}).json()["results"]:
            self.assertEqual((row["amount"], row["transfer_cost"]), ("500.00", "750.00"))
        sell = self.client.post(
            ENTRY,
            dict(
                type="sell",
                asset_code="LOF",
                channel_id=self.target.pk,
                venue="exchange",
                shares=20,
                nav=17,
                trade_date="2026-09-11",
            ),
            content_type="application/json",
        )
        self.assertEqual(sell.status_code, 201, sell.content)
        target = replay_balances(load_ledger(self.user, date.max))[
            self.asset.pk, self.target.pk, "exchange"
        ]
        self.assertEqual((target.realized, target.cost), (40, 450))
        void = reverse("transactions:void", args=[incoming["id"]])
        self.assertEqual(self.client.post(void).status_code, 409)
        self.client.post(reverse("transactions:void", args=[sell.json()["id"]]))
        pair = self.client.post(void).json()
        self.assertEqual([row["status"] for row in pair], ["voided", "voided"])
        self.assertEqual(
            [row["status"] for row in self.move(client_request_id=key).json()], ["voided", "voided"]
        )

    def test_foreign_chain_moves_weighted_pools_and_fee_once(self) -> None:
        """A second same-day transfer uses both pools of its newly credited source."""
        self.asset.currency = "USD"
        self.asset.save()
        self.opening.fx_rate = Decimal(6)
        self.opening.save()
        Transaction.objects.create(
            user=self.user,
            channel=self.source,
            asset=self.asset,
            venue="otc",
            type="buy",
            status="confirmed",
            shares=100,
            amount=2000,
            fx_rate=9,
            trade_date=DAY,
            confirm_date=DAY,
            confirmed_amount=2000,
        )
        last = UserChannel.objects.create(user=self.user, name="last")
        pair = self.move(fee=2).json()
        self.assertEqual(
            [(r["currency"], r["amount"], r["fx_rate"]) for r in pair],
            [("USD", "750.00", "8.000000")] * 2,
        )
        result = self.move(
            from_channel_id=self.target.pk,
            from_venue="exchange",
            to_channel_id=last.pk,
            shares=25,
            fee=None,
        )
        self.assertEqual(result.status_code, 201)
        ledger = load_ledger(self.user, date(2026, 9, 10))
        rows = replay_balances(ledger)
        terminal = rows[self.asset.pk, last.pk, "exchange"]
        self.assertEqual(
            (terminal.original_cost, terminal.cost, terminal.invested), (375, 3000, 3000)
        )
        self.assertEqual(sum(b.invested for b in rows.values()), 24000)
        self.assertEqual((ledger.transfer_fee, sum(b.realized for b in rows.values())), (16, -16))

    def test_backdated_pair_rolls_back_on_first_conflict(self) -> None:
        """The write sees the end-of-day source and every subsequent reservation in order."""
        sell = Transaction.objects.create(
            user=self.user,
            channel=self.source,
            asset=self.asset,
            venue="otc",
            type="sell",
            shares=80,
            trade_date=date(2026, 9, 11),
        )
        conflict = self.move()
        self.assertEqual(conflict.status_code, 409, conflict.content)
        self.assertEqual(
            (int(conflict.json()["transaction_id"]), Decimal(conflict.json()["shortfall"])),
            (sell.pk, 30),
        )
        for day, available in (("2026-09-07", 0), ("2026-09-11", 20)):
            res = self.move(trade_date=day)
            self.assertEqual(
                (res.status_code, Decimal(res.json()["available_shares"])), (400, available)
            )
        self.assertFalse(Transaction.objects.filter(transfer_group__isnull=False).exists())

    def test_validation_isolation_and_empty_destination(self) -> None:
        """Reject unsupported destinations, financial overrides and other users' channels."""
        other = User.objects.create_user("another", email="other@example.invalid")
        ch = UserChannel.objects.create(user=other, name="foreign")
        self.client.logout()
        self.assertEqual(self.move().status_code, 403)
        open_page(self.client, self.user)
        invalid: list[dict[str, Any]] = [
            dict(to_venue="otc", to_channel_id=self.source.pk),
            dict(from_channel_id=ch.pk),
            dict(to_channel_id=ch.pk),
            dict(shares=0),
            dict(shares=-1),
            dict(shares=101),
            dict(fee=-1),
            dict(amount=1),
            dict(fx_rate=1),
            dict(trade_date="2999-01-01"),
        ]
        for fields in invalid:
            with self.subTest(fields=fields):
                self.assertEqual(self.move(**fields).status_code, 400)
        self.asset.is_listed = False
        self.asset.save()
        self.assertEqual(self.move().status_code, 400)
        self.assertFalse(Transaction.objects.filter(transfer_group__isnull=False).exists())
        self.assertEqual(self.move(to_venue="otc", fee=None).status_code, 201)

    def test_half_cent_carry_matches_position_rounding(self) -> None:
        """A half-cent rounds the same on a new receipt, its derived legs and its destination."""
        self.opening.amount = Decimal("0.05")
        self.opening.save()
        pair = self.move().json()
        self.assertEqual([leg["amount"] for leg in pair], ["0.02", "0.02"])
        listed = self.client.get(ENTRY, {"type": "transfer"}).json()["results"]
        self.assertEqual([row["transfer_cost"] for row in listed], ["0.02", "0.02"])
        raw = replay_balances(load_ledger(self.user, date.max))
        self.assertEqual(
            raw[self.asset.pk, self.target.pk, "exchange"].original_cost, Decimal("0.025")
        )

    def test_zero_cost_foreign_fee_uses_available_dated_quote(self) -> None:
        """Zero cost has no weighted rate; an actual foreign fee requires a real dated quote."""
        self.asset.currency = "USD"
        self.asset.save()
        self.opening.amount = Decimal(0)
        self.opening.fx_rate = Decimal(6)
        self.opening.save()
        self.assertEqual(self.move(fee=1).status_code, 400)
        self.assertEqual(self.move(shares=1, fee=None).json()[0]["fx_rate"], "6.000000")
        FxRate.objects.create(date=DAY, base="USD", quote="CNY", rate=7)
        row = self.move(fee=2).json()[0]
        self.assertEqual((row["amount"], row["fx_rate"]), ("0.00", "7.000000"))
        self.assertEqual(load_ledger(self.user, date(2026, 9, 10)).transfer_fee, 14)


class TransferContentionTests(TransactionTestCase):
    """Observe actual PostgreSQL lock waits in both directions and for a duplicate retry."""

    def test_transfer_redemption_and_retry(self) -> None:
        """Competing independent callers see the committed winner's remaining 20 units."""
        user = User.objects.create_user("compete", email="race@example.invalid")
        asset = Asset.objects.create(code="RACE", type="index")
        target = UserChannel.objects.create(user=user, name="dest")
        for first, second in ((TRANSFER, ENTRY), (ENTRY, TRANSFER), (TRANSFER, TRANSFER)):
            source = UserChannel.objects.create(user=user, name="bank")
            base = dict(asset_code=asset.code, shares=80, trade_date=str(DAY))
            payloads: dict[str, dict[str, Any]] = {
                TRANSFER: dict(
                    base,
                    from_channel_id=source.pk,
                    from_venue="otc",
                    to_channel_id=target.pk,
                    to_venue="otc",
                    client_request_id=str(uuid4()),
                ),
                ENTRY: dict(base, channel_id=source.pk, venue="otc", type="sell"),
            }
            Transaction.objects.create(
                user=user,
                asset=asset,
                channel=source,
                type="opening_balance",
                venue="otc",
                amount=1000,
                shares=100,
                trade_date=DAY,
                status="confirmed",
            )

            def send(url: str, data: dict[str, Any]) -> tuple[int, Any]:
                client = APIClient()
                open_page(client, user)
                response = client.post(url, data, format="json")
                return response.status_code, response.json()

            def compete(url: str, data: dict[str, Any], pid: Future[int]) -> tuple[int, Any]:
                try:
                    with connection.cursor() as cursor:
                        cursor.execute("SELECT pg_backend_pid()")
                        pid.set_result(cursor.fetchone()[0])
                    return send(url, data)
                finally:
                    connections.close_all()

            with (
                self.subTest(first=first, second=second),
                ThreadPoolExecutor(max_workers=1) as worker,
            ):
                with transaction.atomic(), connection.cursor() as cursor:
                    win, body = send(first, payloads[first])
                    self.assertEqual(win, 201, body)
                    pid: Future[int] = Future()
                    waiting = worker.submit(compete, second, payloads[second], pid)
                    other_pid = pid.result(timeout=5)
                    until = monotonic() + 5
                    while True:
                        cursor.execute(
                            "SELECT pg_backend_pid() = ANY(pg_blocking_pids(%s))", [other_pid]
                        )
                        if cursor.fetchone()[0]:
                            break
                        self.assertFalse(
                            waiting.done(), "Second request did not wait on the book lock"
                        )
                        self.assertLess(
                            monotonic(),
                            until,
                            "PostgreSQL did not observe two competing connections",
                        )
                        sleep(0.01)
                status, result = waiting.result(timeout=5)
                if first == second:
                    self.assertEqual((status, result), (200, body))
                else:
                    self.assertEqual((status, Decimal(result["available_shares"])), (400, 20))
                key = payloads[TRANSFER]["client_request_id"]
                self.assertEqual(
                    Transaction.objects.filter(client_request_id=key).count(),
                    2 if first == TRANSFER else 0,
                )
