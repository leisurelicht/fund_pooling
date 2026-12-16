"""List API regression tests for audit rows, settlement projections and bounded pagination."""

from datetime import date
from decimal import Decimal
from typing import Any
from uuid import uuid4

from django.contrib.auth.models import User
from django.test import TestCase
from django.urls import reverse
from drf_spectacular.generators import SchemaGenerator

from channels.models import UserChannel
from market_data.models import Asset
from portfolio.domain.ledger import load_ledger
from portfolio.models import (
    RedemptionCancellation,
    RedemptionReceipt,
    Transaction,
    TransactionStatusChange,
)
from sips.models import SIPPlan

PAGE_SIZE = 20


class TransactionListTests(TestCase):
    """Exercise the actual collection URL shared with manual entry."""

    def setUp(self) -> None:
        """Create an authenticated book and a shared asset."""
        self.user = User.objects.create_user("list", email="list@example.invalid")
        self.asset = Asset.objects.create(
            code="LOF42", name="上市基金", type="index", is_listed=True
        )
        self.channel = UserChannel.objects.create(user=self.user, name="银行")
        self.url = reverse("portfolio:transaction-create")
        self.client.force_login(self.user)

    def row(self, **fields: Any) -> Transaction:
        """Default to an unfilled manual subscription."""
        data = dict(
            user=self.user,
            channel=self.channel,
            asset=self.asset,
            amount=500,
            type="buy",
            venue="otc",
            trade_date=date(2026, 9, 7),
        )
        return Transaction.objects.create(**(data | fields))

    def results(self, **params: Any) -> list[dict[str, Any]]:
        """Read through the session-authenticated route."""
        response = self.client.get(self.url, params)
        self.assertEqual(response.status_code, 200, response.content)
        return response.json()["results"]

    def test_plan_creation_filter_is_not_a_ledger_field(self) -> None:
        """A previously advertised plan-only filter must never reach Transaction.objects."""
        response = self.client.get(self.url, {"create_request_id": str(uuid4())})
        self.assertEqual(response.status_code, 400)
        self.assertIn("create_request_id", response.json())

    def test_transaction_and_plan_filter_schemas_are_distinct(self) -> None:
        """Document the receipt lookup and card location only on the plan collection."""
        paths = SchemaGenerator().get_schema(public=True)["paths"]
        plans = reverse("sips:plan-list")
        common = {"asset_code", "channel_id"}
        plan_only = {"create_request_id", "locate"}
        plan_params = {p["name"] for p in paths[plans]["get"]["parameters"]}
        ledger_params = {p["name"] for p in paths[self.url]["get"]["parameters"]}
        self.assertTrue((common | plan_only) <= plan_params)
        self.assertTrue(common <= ledger_params)
        self.assertTrue(plan_only.isdisjoint(ledger_params))

    def test_pagination_order_and_isolation(self) -> None:
        """Page both ways through equal sort keys without duplicates or another user's rows."""
        for i in range(101):
            self.row(amount=i % 3 + 1)
        other = User.objects.create_user("other", email="other@example.invalid")
        outsider = UserChannel.objects.create(user=other, name="另一本账")
        self.row(user=other, channel=outsider)
        self.row(type="sell", shares=1, amount=None)
        first = self.client.get(self.url).json()
        self.assertEqual(set(first), {"count", "previous", "next", "results"})
        self.assertEqual(
            (len(first["results"]), first["count"], first["previous"]), (PAGE_SIZE, 102, None)
        )
        second = self.client.get(first["next"]).json()
        self.assertEqual(len(second["results"]), PAGE_SIZE)
        self.assertTrue(
            {r["id"] for r in first["results"]}.isdisjoint(r["id"] for r in second["results"])
        )
        self.assertEqual(self.client.get(second["previous"]).json()["results"], first["results"])
        for ordering in ("amount", "-amount"):
            rows = self.results(ordering=ordering, page_size=150)
            self.assertEqual(len(rows), 100)
            amounts = [r["amount"] for r in rows]
            self.assertEqual(amounts, sorted(amounts, reverse=ordering == "-amount"))
            self.assertIsNone(self.results(ordering=ordering, page_size=100, page=2)[-1]["amount"])
        self.assertEqual(self.results(channel_id=outsider.pk), [])
        self.client.logout()
        self.assertEqual(self.client.get(self.url).status_code, 403)

    def test_combined_filters_and_restorable_history(self) -> None:
        """Filter audit rows and distinguish the latest void operation."""
        day = date(2026, 9, 8)
        plan = SIPPlan.objects.create(
            user=self.user,
            channel=self.channel,
            asset=self.asset,
            amount=500,
            start_date=day,
            frequency="daily",
        )
        row = self.row(sip_plan=plan, status="voided", source="sip", trade_date=day)
        change = TransactionStatusChange.objects.create(
            transaction=row, previous_status="pending", new_status="voided"
        )
        self.row(venue="exchange", shares=50, nav=10, status="confirmed")
        self.row(
            type="sell", shares=10, amount=0, status="failed", failed_on=day, fee=0, net_proceeds=0
        )
        filters = dict(
            type="buy",
            asset_code=self.asset.code,
            status="voided",
            source="sip",
            channel_id=self.channel.pk,
            venue="otc",
            date_from=day,
            date_to=day,
        )
        (listed,) = self.results(**filters)
        self.assertEqual((listed["id"], listed["restorable_void_id"]), (row.pk, change.pk))
        TransactionStatusChange.objects.create(
            transaction=row, previous_status="confirmed", new_status="voided"
        )
        self.assertIsNone(self.results(**filters)[0]["restorable_void_id"])
        for key, value in dict(
            type="sell",
            asset_code="OTHER",
            status="pending",
            source="manual",
            channel_id=self.channel.pk + 1,
            venue="exchange",
        ).items():
            self.assertEqual(self.results(**(filters | {key: value})), [])
        self.assertEqual([r["id"] for r in self.results(date_from="2026-09-08")], [row.pk])
        self.assertEqual(len(self.results(date_to="2026-09-07")), 2)
        for key, value in dict(
            source="all", ordering="notes", status="other", date_from="wrong"
        ).items():
            self.assertEqual(self.client.get(self.url, {key: value}).status_code, 400)
        self.assertEqual(
            self.client.get(self.url, {"date_from": "2026-09-09", "date_to": str(day)}).status_code,
            400,
        )
        self.assertEqual(len(self.results()), 3)

    def test_pending_default_page_and_explicit_ledger_size(self) -> None:
        """The panel pages five newest applications while the ledger can request twenty."""
        day = date(2026, 9, 8)
        newest = self.row(source="sip", trade_date=day, effective_application_date=day)
        older_ids = [self.row().pk for _ in range(6)]
        ordered_ids = [newest.pk, *reversed(older_ids)]
        self.row(status="voided")
        pending = {"status": "pending"}
        first = self.client.get(self.url, pending).json()
        self.assertEqual(first["count"], 7)
        self.assertEqual([r["id"] for r in first["results"]], ordered_ids[:5])
        self.assertEqual(first["results"][0]["expected_confirm_date"], "2026-09-09")
        self.assertIsNone(first["results"][1]["expected_confirm_date"])
        second = self.client.get(first["next"]).json()
        self.assertEqual([r["id"] for r in second["results"]], ordered_ids[5:])
        self.assertEqual(len(self.results(**pending, page_size=20)), 7)
        self.assertEqual(
            [r["id"] for r in self.results(**pending, source="sip", asset_code=self.asset.code)],
            [newest.pk],
        )

    def test_redemption_fills_replace_parent_amounts_and_fees(self) -> None:
        """Keep receipt nets and unknown fees through deferred cancellation."""
        row = self.row(type="sell", shares=80, amount=None)
        (result,) = self.results()
        self.assertEqual(
            (result["fee"], result["net_proceeds"], result["remaining_shares"]),
            (None, None, "80.0000"),
        )
        RedemptionReceipt.objects.create(
            transaction=row,
            result_version=row.updated_at,
            client_request_id=uuid4(),
            shares=50,
            nav=8,
            amount=400,
            net_proceeds="399.99",
            fee=None,
            fx_rate=1,
            remainder="defer",
            confirm_date=row.trade_date,
        )
        (result,) = self.results()
        self.assertEqual(
            (
                result["shares"],
                result["confirmed_shares"],
                result["cancelled_shares"],
                result["remaining_shares"],
                result["net_proceeds"],
                result["fee"],
            ),
            ("80.0000", "50.0000", "0.0000", "30.0000", "399.99", None),
        )
        RedemptionReceipt.objects.create(
            transaction=row,
            result_version=row.updated_at,
            client_request_id=uuid4(),
            shares=10,
            nav=9,
            amount=90,
            fee=0,
            fx_rate=1,
            remainder="defer",
            confirm_date=row.trade_date,
        )
        RedemptionCancellation.objects.create(
            transaction=row,
            client_request_id=uuid4(),
            cancelled_on=row.trade_date,
            released_shares=20,
        )
        row.status, row.amount, row.net_proceeds = "confirmed", Decimal(490), Decimal("489.99")
        row.save()
        (result,) = self.results()
        self.assertEqual(
            (
                result["confirmed_shares"],
                result["cancelled_shares"],
                result["remaining_shares"],
                result["net_proceeds"],
                result["fee"],
            ),
            ("60.0000", "20.0000", "0.0000", "489.99", None),
        )
        row.receipts.update(fee=0)
        self.assertEqual(self.results()[0]["fee"], "0.00")

    def test_subscription_and_redemption_outcomes(self) -> None:
        """Separate failed, partial and legacy single-row settlements."""
        day = date(2026, 9, 9)
        self.row()
        self.row(status="confirmed", shares=30, nav=10, confirmed_amount=300)
        self.row(status="confirmed", shares=50, nav=10)
        self.row(status="failed", failed_on=day, confirmed_amount=0)
        self.row(
            type="sell", status="failed", failed_on=day, shares=80, amount=0, fee=0, net_proceeds=0
        )
        self.row(type="sell", status="confirmed", shares=10, amount=80, fee=2)
        rows = self.results(type="buy", ordering="trade_date")
        self.assertEqual(
            [(r["confirmed_amount"], r["refund_amount"]) for r in rows],
            [("0.00", "500.00"), ("500.00", "0.00"), ("300.00", "200.00"), (None, None)],
        )
        old, failed = self.results(type="sell")
        self.assertEqual((old["confirmed_shares"], old["net_proceeds"]), ("10.0000", "78.00"))
        self.assertEqual(
            (
                failed["shares"],
                failed["confirmed_shares"],
                failed["remaining_shares"],
                failed["failed_on"],
                failed["net_proceeds"],
                failed["refund_amount"],
            ),
            ("80.0000", "0.0000", "0.0000", str(day), "0.00", None),
        )

    def test_void_preserves_prior_single_fill_but_does_not_book_it(self) -> None:
        """A confirmed legacy row has the same audit amounts after void and no ledger effects."""
        day = date(2026, 9, 8)
        sold = self.row(
            type="sell", amount=280, shares=20, nav=14, fee=2, status="confirmed", confirm_date=day
        )
        bought = self.row(status="confirmed", shares=50, nav=10, confirm_date=day)
        keys = ["confirmed_amount", "refund_amount", "confirmed_shares", "net_proceeds", "fee"]
        before = {r["id"]: [r[key] for key in keys] for r in self.results()}
        Transaction.objects.filter(pk__in=[sold.pk, bought.pk]).update(status="voided")
        after = {r["id"]: [r[key] for key in keys] for r in self.results(status="voided")}
        self.assertEqual(before, after)
        self.assertEqual(after[sold.pk][2:4], ["20.0000", "278.00"])
        self.assertEqual(after[bought.pk][:2], ["500.00", "0.00"])
        ledger = load_ledger(self.user, day)
        self.assertEqual(ledger.settlements, [])
        self.assertEqual(ledger.net_inflow, 0)
        self.assertEqual(ledger.in_transit, 0)
        self.row(type="sell", amount=280, shares=20, nav=14, fee=2, status="voided")
        unfilled = self.results(type="sell")[0]
        self.assertEqual((unfilled["confirmed_shares"], unfilled["net_proceeds"]), ("0.0000", None))
        undated = self.row(status="voided", source="sip", amount=600, shares=60, nav=10)
        TransactionStatusChange.objects.create(
            transaction=undated, previous_status="confirmed", new_status="voided"
        )
        self.assertEqual(self.results(source="sip")[0]["confirmed_amount"], "600.00")

    def test_undated_voided_sales_use_net_or_immediate_execution(self) -> None:
        """A recorded net (including zero) or an exchange execution survives a later void."""
        payload = dict(
            asset_code=self.asset.code,
            channel_id=self.channel.pk,
            venue="exchange",
            trade_date="2026-09-01",
        )
        self.assertEqual(
            self.client.post(
                self.url,
                payload | dict(type="opening_balance", shares=100, amount=1000),
                content_type="application/json",
            ).status_code,
            201,
        )
        sale = self.client.post(
            self.url,
            payload | dict(type="sell", shares=20, nav=14, fee=2),
            content_type="application/json",
        )
        self.assertEqual(sale.status_code, 201, sale.content)
        sale_id = sale.json()["id"]
        self.assertIsNone(sale.json()["confirm_date"])
        exchange_no_net = self.row(
            venue="exchange", type="sell", status="confirmed", shares=20, amount=280, fee=2, nav=14
        )
        net = self.row(
            type="sell", status="confirmed", shares=20, amount=280, fee=None, net_proceeds="277.98"
        )
        zero_net = self.row(
            type="sell", status="confirmed", shares=20, amount=5, fee=None, net_proceeds=0
        )
        pending = self.row(type="sell", status="pending", shares=20, amount=280, fee=2, nav=14)
        failed = self.row(
            type="sell",
            status="failed",
            shares=20,
            amount=0,
            fee=0,
            net_proceeds=0,
            failed_on=date(2026, 9, 8),
        )
        Transaction.objects.filter(type="sell").update(status="voided")
        rows = {
            r["id"]: (r["shares"], r["confirmed_shares"], r["net_proceeds"])
            for r in self.results(type="sell", status="voided")
        }
        self.assertEqual(
            rows,
            {
                sale_id: ("20.0000", None, "278.00"),
                exchange_no_net.pk: ("20.0000", None, "278.00"),
                net.pk: ("20.0000", "20.0000", "277.98"),
                zero_net.pk: ("20.0000", "20.0000", "0.00"),
                pending.pk: ("20.0000", "0.0000", None),
                failed.pk: ("20.0000", "0.0000", "0.00"),
            },
        )
