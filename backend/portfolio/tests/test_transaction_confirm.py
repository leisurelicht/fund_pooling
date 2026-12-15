"""Public OTC confirmation and dated accounting regressions on PostgreSQL."""

from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta
from decimal import Decimal
from threading import Barrier
from typing import Any
from uuid import uuid4

from django.contrib.auth.models import User
from django.db import connections
from django.test import Client, TransactionTestCase
from django.urls import reverse

from portfolio.domain.ledger import load_ledger
from portfolio.domain.snapshots import settle_day
from portfolio.models import (
    Asset,
    AssetPrice,
    AssetRule,
    Channel,
    DailySnapshot,
    SIPPlan,
    Transaction,
)


class ConfirmationBook:
    """A private holding with 100 units and 1,000 CNY of opening cost."""

    mon = date(2026, 11, 16)
    tue = mon + timedelta(days=1)
    wed = mon + timedelta(days=2)
    thu = mon + timedelta(days=3)
    fri = mon + timedelta(days=4)
    user: User
    asset: Asset
    bank: Channel
    client: Client

    def seed(self) -> None:
        """Create dates and ownership through the normal model contracts."""
        self.user = User.objects.create_user("otc", email="otc@example.invalid")
        self.asset = Asset.objects.create(code="OTC", type="index", name="基金")
        self.bank = Channel.objects.create(user=self.user, name="本账本")
        self.client.force_login(self.user)
        self.order("opening_balance", amount=1000, shares=100, status="confirmed")

    def order(self, kind: str, **fields: Any) -> Transaction:
        """Enter the original application without pre-registering a result."""
        return Transaction.objects.create(
            **(
                dict(
                    user=self.user,
                    asset=self.asset,
                    channel=self.bank,
                    type=kind,
                    venue="otc",
                    trade_date=self.mon,
                )
                | fields
            )
        )

    def url(self, order: Transaction) -> str:
        """Confirmation accepts one original application id."""
        return reverse("portfolio:transaction-confirm", args=[order.pk])

    def post(self, order: Transaction, **data: Any) -> Any:
        """Submit a platform result through the authenticated router."""
        return self.client.post(self.url(order), data, content_type="application/json")

    def partial(self, order: Transaction, **overrides: Any) -> dict[str, Any]:
        """Fifty of eighty shares are filled on Wednesday."""
        return (
            dict(
                shares="50",
                nav="8.0001",
                fee="5",
                net_proceeds="395.00",
                confirm_date=str(self.wed),
                remainder_action="defer",
                client_request_id=str(uuid4()),
                version=order.updated_at.isoformat(),
            )
            | overrides
        )

    def holdings(self, day: date) -> tuple[Decimal, Decimal, Decimal]:
        """Inspect actual holdings, free units, and that day's cash flow."""
        ledger = load_ledger(self.user, day)
        held = sum((s.share_change for s in ledger.settlements), Decimal(0))
        free = held - ledger.reserved_shares[self.asset.pk, self.bank.pk, "otc"]
        return held, free, ledger.net_inflow


class ConfirmationTests(ConfirmationBook, TransactionTestCase):
    """Registration, retry and failure paths use the public API and the real ledger."""

    def setUp(self) -> None:
        """Open the private book."""
        self.seed()

    def test_buy_partial_and_full_with_required_inputs_and_range(self) -> None:
        """The debit stays in transit until the platform date and only accepted cost is invested."""
        order = self.order("buy", amount=500)
        for day in (self.mon, self.tue, self.wed, self.thu, self.fri):
            AssetPrice.objects.create(asset=self.asset, kind="nav", date=day, price=10)
            settle_day(self.user, day)
        data = dict(
            confirm_date=str(self.wed),
            confirmed_amount="300",
            fee="5",
            effective_application_date=str(self.tue),
            shares="29.5",
            nav="10",
        )
        for patch in (
            {"confirm_date": str(self.mon)},
            {"confirmed_amount": "501"},
            {"fee": "300"},
            {"confirm_date": "2099-01-01"},
        ):
            self.assertEqual(self.post(order, **(data | patch)).status_code, 400)
        for field in ("nav", "shares"):
            response = self.post(order, **{k: v for k, v in data.items() if k != field})
            self.assertIn(field, response.json())
        order.refresh_from_db()
        self.assertIsNone(order.confirm_date)
        self.assertEqual(load_ledger(self.user, self.fri).in_transit, 500)
        result = self.post(order, **data).json()
        interval = {"from_date": str(self.wed), "to_date": str(self.fri)}
        self.assertEqual(result["recalculate_ranges"], [interval])
        self.assertEqual(
            (result["amount"], result["confirmed_amount"], result["refund_amount"]),
            ("500.00", "300.00", "200.00"),
        )
        self.assertEqual(self.post(order, **data).json(), result)
        self.assertEqual(self.post(order, **(data | {"shares": "30"})).status_code, 409)
        self.assertEqual(load_ledger(self.user, self.tue).in_transit, 500)
        self.assertEqual(self.holdings(self.wed), (Decimal("129.5"), Decimal("129.5"), -200))
        self.assertEqual(DailySnapshot.objects.get(user=self.user, date=self.wed).in_transit, 500)
        url = reverse("portfolio:snapshot-recalculate")
        for _ in range(2):
            self.assertEqual(
                self.client.post(url, interval, content_type="application/json").status_code, 200
            )
            snap = DailySnapshot.objects.get(user=self.user, date=self.wed)
            self.assertEqual(
                (snap.remaining_cost, snap.in_transit, snap.net_inflow), (1300, 0, -200)
            )
        second = self.order("buy", amount=500, shares=50, nav=10)
        full = self.post(second, confirm_date=self.wed).json()
        self.assertEqual((full["confirmed_amount"], full["refund_amount"]), ("500.00", "0.00"))
        order.status = "voided"
        order.save()
        self.assertEqual(load_ledger(self.user, self.wed).net_inflow, 0)

    def test_plan_confirm_count_failure_release_and_closed_date_plan(self) -> None:
        """A failed deduction releases a slot, a valid confirmation completes one installment."""
        plan = SIPPlan.objects.create(
            user=self.user,
            asset=self.asset,
            channel=self.bank,
            amount=500,
            start_date=self.mon,
            frequency="daily",
            end_type="by_count",
            end_count=1,
        )
        data = dict(
            type="buy",
            venue="otc",
            asset_code=self.asset.code,
            channel_id=self.bank.pk,
            sip_plan_id=plan.pk,
            trade_date=str(self.mon),
            amount="500",
        )
        url = reverse("portfolio:transaction-create")

        def entry(day: date) -> Any:
            return self.client.post(
                url, data | {"trade_date": str(day)}, content_type="application/json"
            )

        first = Transaction.objects.get(pk=entry(self.mon).json()["id"])
        self.assertEqual(self.post(first, nav="10", confirm_date=self.wed).status_code, 400)
        self.assertEqual(entry(self.tue).status_code, 409)
        failed = dict(outcome="failed", failed_on=str(self.wed))
        result = self.post(first, **failed).json()
        self.assertEqual(result["refund_amount"], "500.00")
        self.assertIsNone(result["confirm_date"])
        self.assertEqual(self.post(first, **failed).json(), result)
        self.assertEqual(
            self.post(first, **(failed | {"failed_on": str(self.thu)})).status_code, 409
        )
        self.assertEqual(
            self.post(first, shares=50, nav=10, confirm_date=self.wed).status_code, 409
        )
        self.assertEqual(self.holdings(self.wed), (100, 100, -500))
        self.assertEqual(load_ledger(self.user, self.tue).in_transit, 500)
        second = Transaction.objects.get(pk=entry(self.thu).json()["id"])
        self.assertEqual(
            self.post(
                second, shares=30, nav=10, confirmed_amount=300, confirm_date=self.fri
            ).status_code,
            200,
        )
        plan.refresh_from_db()
        self.assertEqual(plan.status, "ended")
        self.assertEqual(plan.transactions.filter(status="confirmed").count(), 1)
        self.assertEqual(entry(self.fri).status_code, 409)
        plan.end_type, plan.end_date = "by_date", self.thu
        plan.save()
        late = self.order(
            "buy", amount=900, shares=90, nav=10, sip_plan=plan, source="sip", trade_date=self.tue
        )
        self.assertEqual(self.post(late, confirm_date=self.fri).status_code, 200)
        plan.refresh_from_db()
        self.assertEqual(plan.status, "ended")

    def test_receipt_fee_priority_legacy_input_and_zero(self) -> None:
        """Gross, disclosed fees and net are independent facts; unknown never becomes zero."""
        cases: list[tuple[dict[str, Any], str, str | None]] = [
            ({"net_proceeds": "795"}, "795.00", "5.00"),
            ({}, "795.01", "5.00"),
            ({"fee": None, "net_proceeds": "795"}, "795.00", None),
            ({"fee": "0", "net_proceeds": "0"}, "0.00", "0.00"),
        ]
        for payload, net, fee in cases:
            sale = self.order("sell", shares=100, fee=5, nav="8.0001")
            if payload.get("fee", 1) is None:
                self.assertEqual(self.post(sale, fee=None, confirm_date=self.wed).status_code, 400)
            data = dict(confirm_date=str(self.wed)) | payload
            result = self.post(sale, **data).json()
            self.assertEqual(
                (result["amount"], result["net_proceeds"], result["fee"]), ("800.01", net, fee)
            )
            self.assertEqual(self.post(sale, **data).json(), result)
            self.assertEqual(self.holdings(self.wed), (0, 0, -Decimal(net)))
            sale.status = "voided"
            sale.save(update_fields=["status"])

    def test_deferred_cancellation_rollback_and_protected_history(self) -> None:
        """A cancellation is not a zero fill and a delayed retry cannot consume the remainder."""
        sale = self.order("sell", shares=80)
        request = self.partial(sale)
        for omitted in ("remainder_action", "client_request_id", "version"):
            self.assertEqual(
                self.post(sale, **{k: v for k, v in request.items() if k != omitted}).status_code,
                400,
            )
        result = self.post(sale, **request).json()
        self.assertEqual((result["remaining_shares"], result["status"]), ("30.0000", "pending"))
        self.assertEqual(self.post(sale, **request).json(), result)
        self.assertEqual(self.post(sale, **(request | {"fee": "4"})).status_code, 409)
        self.assertEqual(self.post(sale, outcome="failed", failed_on=self.thu).status_code, 409)
        detail = reverse("portfolio:transaction-detail", args=[sale.pk])
        for response in (
            self.client.patch(detail, {}),
            self.client.delete(detail),
            self.client.post(reverse("portfolio:transaction-void", args=[sale.pk])),
        ):
            self.assertEqual(response.status_code, 409)
            self.assertEqual(self.holdings(self.thu), (50, 20, 0))
            self.assertEqual(sale.receipts.count(), 1)
        self.assertEqual(self.holdings(self.wed), (50, 20, -395))
        cancelled = dict(
            outcome="cancel_remainder", client_request_id=str(uuid4()), cancelled_on=str(self.fri)
        )
        self.assertEqual(self.post(sale, **cancelled, version=request["version"]).status_code, 409)
        self.assertEqual(
            self.post(
                sale, **(cancelled | {"cancelled_on": str(self.tue)}), version=result["version"]
            ).status_code,
            400,
        )
        cancelled["version"] = result["version"]
        closed = self.post(sale, **cancelled).json()
        self.assertEqual(self.post(sale, **cancelled).json(), closed)
        self.assertEqual(
            self.post(sale, **(cancelled | {"cancelled_on": str(self.thu)})).status_code, 409
        )
        self.assertEqual(self.holdings(self.thu), (50, 20, 0))
        self.assertEqual(self.holdings(self.fri), (50, 50, 0))
        self.assertEqual(
            self.client.get(detail).json()["remainder_cancellation"]["released_shares"], "30.0000"
        )
        self.assertEqual(self.post(sale, **request).json(), result)
        self.assertEqual(sale.receipts.count(), 1)

    def test_next_fill_has_independent_fee_rate_and_reservation(self) -> None:
        """A later receipt changes only the balance of its own application."""
        self.asset.currency = "USD"
        self.asset.save()
        another = self.order("sell", shares=10)
        sale = self.order("sell", shares=80, fee=4, fx_rate=7)
        first_request = self.partial(sale, fx_rate="6")
        first = self.post(sale, **first_request).json()
        self.assertEqual(self.holdings(self.wed), (50, 10, -2370))
        second = dict(
            confirm_date=str(self.fri),
            version=first["version"],
            client_request_id=str(uuid4()),
            net_proceeds="329",
            fx_rate="6.5",
        )
        self.assertEqual(self.post(sale, **second).status_code, 400)
        result = self.post(sale, **second, nav=11).json()
        self.assertEqual(
            (result["confirmed_shares"], result["remaining_shares"], result["fee"]),
            ("80.0000", "0.0000", None),
        )
        self.assertIsNone(result["receipts"][-1]["fee"])
        self.assertEqual(self.post(sale, **first_request).json(), first)
        self.assertEqual(self.holdings(self.fri), (20, 10, Decimal("-2138.5")))
        self.assertEqual(self.post(another, outcome="failed", failed_on=self.thu).status_code, 200)
        self.assertEqual(self.holdings(self.fri), (20, 20, Decimal("-2138.5")))

    def test_historical_deferred_receipt_retry_and_independent_cancellation(self) -> None:
        """An older split receipt can lack a request hash, explicit net and parent totals."""
        sale = self.order("sell", shares=80, amount=None)
        key = str(uuid4())
        sale.receipts.create(
            client_request_id=key,
            confirm_date=self.wed,
            shares=50,
            nav=8,
            amount=400,
            fee=5,
            fx_rate=1,
            remainder="defer",
        )
        old = self.partial(sale, client_request_id=key, nav=8, net_proceeds=395)
        prior = self.post(sale, **old).json()
        self.assertEqual((prior["remaining_shares"], prior["net_proceeds"]), ("30.0000", "395.00"))
        detail = reverse("portfolio:transaction-detail", args=[sale.pk])
        current = self.client.get(detail).json()
        self.assertEqual(prior["version"], current["version"])
        self.assertEqual((current["amount"], current["nav"]), ("400.00", "8.0000"))
        self.assertEqual(
            self.post(sale, **{k: v for k, v in old.items() if k != "shares"}).status_code, 409
        )
        self.assertEqual(
            self.post(sale, **{k: v for k, v in old.items() if k != "fee"}).status_code, 409
        )
        self.assertEqual(self.post(sale, **(old | {"net_proceeds": 390})).status_code, 409)
        closed = self.post(
            sale,
            outcome="cancel_remainder",
            cancelled_on=self.fri,
            client_request_id=str(uuid4()),
            version=prior["version"],
        ).json()
        self.assertEqual(
            (closed["amount"], closed["fee"], closed["net_proceeds"]), ("400.00", "5.00", "395.00")
        )
        self.assertEqual(
            (self.holdings(self.wed), self.holdings(self.fri)), ((50, 20, -395), (50, 50, 0))
        )
        self.assertEqual(self.post(sale, **old).json(), prior | {"version": None})
        self.assertEqual(self.client.get(detail).json()["version"], closed["version"])

    def test_legacy_inherited_nav_survives_a_later_fill(self) -> None:
        """Verify inherited NAV before and after closure, also with no intervening retry."""
        for prior_retry in (True, False):
            sale = self.order("sell", shares=80, nav=8)
            receipt = sale.receipts.create(
                client_request_id=uuid4(),
                confirm_date=self.wed,
                shares=50,
                nav=8,
                amount=400,
                net_proceeds=395,
                fee=None,
                fx_rate=1,
                remainder="defer",
            )
            request = self.partial(
                sale, client_request_id=str(receipt.client_request_id), net_proceeds=395
            )
            del request["nav"], request["fee"]
            if prior_retry:
                self.assertEqual(self.post(sale, **request).status_code, 200)
            version = self.client.get(
                reverse("portfolio:transaction-detail", args=[sale.pk])
            ).json()["version"]
            final = self.post(
                sale,
                client_request_id=str(uuid4()),
                version=version,
                confirm_date=self.fri,
                nav=9,
                fee=0,
            )
            self.assertEqual(final.status_code, 200)
            sale.refresh_from_db()
            self.assertIsNone(sale.nav)
            replay = self.post(sale, **request)
            self.assertEqual(replay.status_code, 200)
            self.assertEqual(
                (replay.json()["remaining_shares"], replay.json()["nav"], replay.json()["version"]),
                ("30.0000", "8.0000", None),
            )
            self.assertEqual(self.post(sale, **(request | {"nav": 9})).status_code, 409)
            self.assertEqual(sale.receipts.count(), 2)
            sale.status = "voided"
            sale.save(update_fields=["status"])

        unpriced = self.order("sell", shares=80)
        receipt = unpriced.receipts.create(
            client_request_id=uuid4(),
            confirm_date=self.wed,
            shares=50,
            nav=8,
            amount=400,
            net_proceeds=395,
            fee=None,
            fx_rate=1,
            remainder="defer",
        )
        request["client_request_id"] = str(receipt.client_request_id)
        # A value added to the mutable parent later is not proof it was originally supplied.
        unpriced.nav = Decimal(8)
        unpriced.save()
        self.assertEqual(self.post(unpriced, **request).status_code, 409)
        self.assertEqual(self.post(unpriced, **(request | {"nav": 8})).status_code, 200)

    def test_legacy_full_net_and_receipt_amount_sort(self) -> None:
        """Old full fills accept their verifiable net and split fills sort by actual gross."""
        single = self.order(
            "sell", shares=50, nav=8, amount=400, fee=5, status="confirmed", confirm_date=self.tue
        )
        result = self.post(single, shares=50, nav=8, fee=5, confirm_date=self.tue, net_proceeds=395)
        self.assertEqual(result.status_code, 200)
        self.assertEqual(self.post(single, confirm_date=self.tue).json(), result.json())
        self.assertEqual(
            self.post(single, confirm_date=self.tue, net_proceeds=394).status_code, 409
        )
        split = self.order("sell", shares=50, nav=10, amount=500, fee=10)
        split.receipts.create(
            client_request_id=uuid4(),
            confirm_date=self.tue,
            shares=20,
            nav=8,
            amount=160,
            fee=None,
            net_proceeds=158,
            fx_rate=1,
            remainder="defer",
        )
        url = reverse("portfolio:transaction-create")
        data = self.client.get(url, {"type": "sell", "ordering": "amount"}).json()["results"]
        self.assertEqual(
            [(r["amount"], r["nav"], r["fee"]) for r in data],
            [("160.00", "8.0000", None), ("400.00", "8.0000", "5.00")],
        )

    def test_verified_t_before_debit_and_explicit_clear(self) -> None:
        """Date each share, cash and refund on the platform day even if the debit posts later."""
        order = self.order("buy", amount=500, trade_date=self.wed)
        for day in (self.mon, self.tue, self.wed):
            AssetPrice.objects.create(asset=self.asset, kind="nav", date=day, price=10)
            settle_day(self.user, day)
        facts = dict(shares=30, nav=10, confirmed_amount=300, confirm_date=self.tue)
        self.assertEqual(self.post(order, **facts).status_code, 400)
        result = self.post(order, **facts, effective_application_date=self.mon).json()
        self.assertEqual(
            (result["trade_date"], result["effective_application_date"], result["confirm_date"]),
            (str(self.wed), str(self.mon), str(self.tue)),
        )
        self.assertEqual(self.holdings(self.mon), (100, 100, 0))
        self.assertEqual(self.holdings(self.tue), (130, 130, -200))
        self.assertEqual(self.holdings(self.wed), (130, 130, 500))
        ledger = load_ledger(self.user, self.tue)
        self.assertNotIn(self.wed, ledger.investor_flows)
        self.assertEqual(ledger.in_transit, 0)
        recalculated = self.client.post(
            reverse("portfolio:snapshot-recalculate"),
            result["recalculate_ranges"][0],
            content_type="application/json",
        ).json()
        self.assertEqual(recalculated["recalculated"], [str(self.tue), str(self.wed)])
        for day, net in ((self.tue, -200), (self.wed, 500)):
            snap = DailySnapshot.objects.get(user=self.user, date=day)
            self.assertEqual(
                (snap.total_market_value, snap.remaining_cost, snap.in_transit, snap.net_inflow),
                (1300, 1300, 0, net),
            )
        newer = self.order(
            "buy", amount=500, trade_date=self.mon, effective_application_date=self.thu
        )
        self.assertEqual(self.post(newer, **facts).status_code, 400)
        cleared = self.post(newer, **facts, effective_application_date=None).json()
        self.assertIsNone(cleared["effective_application_date"])
        self.assertIsNone(
            self.client.get(reverse("portfolio:transaction-detail", args=[newer.pk])).json()[
                "effective_application_date"
            ]
        )

    def test_platform_redemption_before_original_date_checks_historical_units(self) -> None:
        """The earlier application reserves units and its fill releases only its own balance."""
        order = self.order("sell", shares=80, trade_date=self.wed)
        before_opening = self.mon - timedelta(days=1)
        early = self.post(
            order, confirm_date=self.tue, effective_application_date=before_opening, nav=8, fee=0
        )
        self.assertEqual(early.status_code, 400)
        self.assertEqual(order.receipts.count(), 0)
        self.assertEqual(self.holdings(self.tue), (100, 100, 0))
        actual = self.post(
            order, confirm_date=self.tue, effective_application_date=self.mon, nav=8, fee=0
        )
        self.assertEqual(actual.status_code, 200)
        self.assertEqual(self.holdings(self.mon), (100, 20, 0))
        self.assertEqual(self.holdings(self.tue), (20, 20, -640))
        self.assertEqual(self.holdings(self.wed), (20, 20, 0))

    def test_inline_cancel_commits_historical_holding_restrictions(self) -> None:
        """Closing a position cannot invalidate a later dividend's holding entitlement."""
        order = self.order("sell", shares=80, fee=4)
        result = self.post(order, **self.partial(order, remainder_action="cancel")).json()
        self.assertEqual((result["cancelled_shares"], result["status"]), ("30.0000", "confirmed"))
        self.assertEqual(self.holdings(self.wed), (50, 50, -395))
        sale = self.order("sell", shares=50, trade_date=self.thu)
        action = self.order(
            "cash_dividend", amount=10, shares=0, status="confirmed", trade_date=self.fri
        )
        conflict = self.post(sale, confirm_date=self.thu, nav=10, fee=0)
        self.assertEqual(conflict.status_code, 409)
        self.assertEqual(conflict.json()["transaction_id"], str(action.pk))
        sale.refresh_from_db()
        self.assertEqual((sale.status, sale.receipts.count()), ("pending", 0))

    def test_estimates_legacy_dates_and_owner_checks(self) -> None:
        """Preview and first confirmation share product rules and require ledger ownership."""
        previous_friday = self.mon - timedelta(days=3)
        order = self.order("buy", amount=500, trade_date=previous_friday)
        url = self.url(order)
        detail = reverse("portfolio:transaction-detail", args=[order.pk])
        params = {"effective_application_date": str(previous_friday)}
        self.assertEqual(
            self.client.get(url, params).json()["expected_confirm_date"], str(self.mon)
        )
        self.asset.type = "qdii"
        self.asset.save()
        self.assertEqual(
            self.client.get(url, params).json()["expected_confirm_date"], str(self.tue)
        )
        AssetRule.objects.create(
            asset=self.asset,
            effective_from=previous_friday,
            confirmation_days=3,
            announcement="确认规则公告",
        )
        self.assertEqual(
            self.client.get(url, params).json()["expected_confirm_date"], str(self.wed)
        )
        self.assertIsNone(self.client.get(detail).json()["expected_confirm_date"])
        actual = dict(confirm_date=self.wed, effective_application_date=self.tue, shares=10, nav=30)
        self.assertEqual(self.post(order, **actual).status_code, 200)
        other = User.objects.create_user("other", email="else@example.invalid")
        self.client.force_login(other)
        for response in (
            self.client.get(url, params),
            self.client.get(detail),
            self.post(order, **actual),
        ):
            self.assertEqual(response.status_code, 404)
        self.client.logout()
        self.assertEqual(self.post(order, **actual).status_code, 403)
        self.client.force_login(self.user)
        order.status = "voided"
        order.save(update_fields=["status"])
        self.assertEqual(self.post(order, **actual).status_code, 400)


class ConfirmationRaces(ConfirmationBook, TransactionTestCase):
    """Separate PostgreSQL connections contend for one application and its reservations."""

    def setUp(self) -> None:
        """Seed the public ledger before starting the independent requests."""
        self.seed()

    def race(self, order: Transaction, *payloads: dict[str, Any]) -> list[int]:
        """Start requests together and close each worker's database connections."""
        gate = Barrier(len(payloads))

        def worker(data: dict[str, Any]) -> int:
            try:
                client = Client()
                client.force_login(self.user)
                gate.wait(timeout=5)
                return client.post(
                    self.url(order), data, content_type="application/json"
                ).status_code
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=len(payloads)) as pool:
            return sorted(pool.map(worker, payloads))

    def test_same_receipt_retry_different_receipts_and_cancel_against_fill(self) -> None:
        """Identical requests release once, competing outcomes only accept one version."""
        sale = self.order("sell", shares=80)
        req = self.partial(sale)
        self.assertEqual(self.race(sale, req, req), [200, 200])
        sale.refresh_from_db()
        common = {"version": sale.updated_at.isoformat(), "client_request_id": str(uuid4())}
        cancel = common | {"outcome": "cancel_remainder", "cancelled_on": str(self.fri)}
        finish = common | {
            "client_request_id": str(uuid4()),
            "nav": 10,
            "fee": 0,
            "confirm_date": str(self.fri),
        }
        self.assertEqual(self.race(sale, cancel, finish), [200, 409])
        self.assertIn(self.holdings(self.fri), [(20, 20, -300), (50, 50, 0)])
        sale.status = "voided"
        sale.save(update_fields=["status"])
        other = self.order("sell", shares=80)
        self.assertEqual(
            self.race(other, self.partial(other), self.partial(other, shares="40")), [200, 409]
        )
        self.assertEqual(other.receipts.count(), 1)

    def test_zero_fill_failure_races_the_first_fill(self) -> None:
        """A failure cannot erase a concurrent fill or reserve its units twice."""
        sale = self.order("sell", shares=80)
        self.assertEqual(
            self.race(sale, {"outcome": "failed", "failed_on": str(self.wed)}, self.partial(sale)),
            [200, 409],
        )
        self.assertIn(self.holdings(self.wed), [(100, 100, 0), (50, 20, -395)])
