"""End-to-end ledger mutation, two-row statement review, and independent writer regressions."""

from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta
from decimal import Decimal
from threading import Barrier
from typing import Any
from unittest.mock import patch
from uuid import uuid4

from django.contrib.auth.models import User
from django.db import connections, transaction
from django.db.models.deletion import RestrictedError
from django.test import Client, TransactionTestCase
from django.urls import reverse

from channels.models import UserChannel
from core.tests.clients import open_page
from market_data.models import AssetPrice
from sips.models import SIPPlan, SIPReconciliation
from snapshots.models import DailySnapshot
from snapshots.rebuilds import run_rebuild
from snapshots.settlement import settle_day
from transactions.domain.ledger import load_ledger
from transactions.models import Transaction
from transactions.tests.confirmation_book import ConfirmationBook


class VoidRestoreTests(ConfirmationBook, TransactionTestCase):
    """Use the public routes and verify quantities on the original book and plan."""

    def setUp(self) -> None:
        """Start each choice from the same eleven of twelve confirmed installments."""
        self.seed()
        self.plan = SIPPlan.objects.create(
            user=self.user,
            asset=self.asset,
            channel=self.bank,
            amount=500,
            start_date=self.mon - timedelta(days=30),
            frequency="daily",
            end_type="by_count",
            end_count=12,
        )
        for n in range(11):
            self.order(
                "buy",
                amount=500,
                shares=50,
                status="confirmed",
                source="sip",
                sip_plan=self.plan,
                trade_date=self.mon - timedelta(days=n + 1),
            )

    def debit(self, day: date, *, amount: int = 500) -> Transaction:
        """Post an actual platform debit through the normal plan-linked entry flow."""
        response = self.client.post(
            reverse("transactions:list"),
            {
                "type": "buy",
                "venue": "otc",
                "amount": amount,
                "trade_date": str(day),
                "sip_plan_id": self.plan.pk,
                "asset_code": self.asset.code,
                "channel_id": self.bank.pk,
            },
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 201, response.content)
        return Transaction.objects.get(pk=response.json()["id"])

    def action(self, order: Transaction, action: str, **data: Any) -> Any:
        """Use one authenticated write endpoint."""
        return self.client.post(
            reverse("transactions:" + action, args=[order.pk]),
            data,
            content_type="application/json",
        )

    def pair(self) -> tuple[Transaction, Transaction, dict[str, Any]]:
        """A void operation releases the exact slot subsequently occupied by the Tuesday debit."""
        original = self.debit(self.mon)
        void_id = self.action(original, "void").json()["restorable_void_id"]
        replacement = self.debit(self.tue)
        conflict = self.action(original, "restore", void_id=void_id)
        self.assertEqual(conflict.status_code, 409)
        review = conflict.json()
        self.assertTrue(review["can_reconcile"])
        self.assertEqual(
            (review["original"]["id"], review["replacement"]["id"]), (original.pk, replacement.pk)
        )
        return (
            original,
            replacement,
            dict(
                void_id=void_id,
                replacement_id=replacement.pk,
                original_version=review["original"]["version"],
                replacement_version=review["replacement"]["version"],
                client_request_id=str(uuid4()),
            ),
        )

    def test_receipt_failure_rolls_back_both_debits_and_slot(self) -> None:
        """A review is retriable even if materializing the durable acknowledgement failed."""
        original, replacement, data = self.pair()
        decision = data | {"decision": "original_only"}
        slot = replacement.installment_slot.slot
        with (
            patch(
                "transactions.views.void.reconciliation_receipt", side_effect=ValueError("receipt")
            ),
            self.assertLogs("django.request", level="ERROR"),
            self.assertRaisesRegex(ValueError, "receipt"),
        ):
            self.action(original, "restore", **decision)
        original.refresh_from_db()
        replacement.refresh_from_db()
        self.assertEqual((original.status, replacement.status), ("voided", "pending"))
        self.assertEqual(replacement.installment_slot.slot, slot)
        self.assertFalse(SIPReconciliation.objects.exists())
        retry = self.action(original, "restore", **decision)
        self.assertEqual(retry.status_code, 200, retry.content)
        self.assertEqual(SIPReconciliation.objects.get().result, retry.json())

    def check_choice(self, decision: str, expected: tuple[str, str], completed: int) -> None:
        """Check cash, slot count, audit, completed progress and exact replay after later fills."""
        original, replacement, data = self.pair()
        req = data | {"decision": decision}
        response = self.action(original, "restore", **req)
        self.assertEqual(response.status_code, 200, response.content)
        original.refresh_from_db()
        replacement.refresh_from_db()
        self.assertEqual((original.status, replacement.status), expected)
        units = expected.count("pending")
        self.assertEqual(load_ledger(self.user, self.wed).in_transit, 500 * units)
        for order in (original, replacement):
            detail = self.client.get(reverse("transactions:detail", args=[order.pk])).json()
            self.assertEqual(detail["reconciliations"][0]["replacement_id"], replacement.pk)
            if order.status == "pending":
                self.assertEqual(
                    self.post(order, confirm_date=self.wed, shares=50, nav=10).status_code, 200
                )
        self.assertEqual(self.action(original, "restore", **req).json(), response.json())
        self.assertEqual(SIPReconciliation.objects.count(), 1)
        self.assertEqual(self.plan.transactions.count(), 13)
        row = self.client.get(reverse("sips:plan-list")).json()["results"][0]
        self.assertEqual(
            (
                row["confirmed_count"],
                row["pending_count"],
                Decimal(row["total_invested"]),
                row["end_count"],
                row["next_deduction_date"],
            ),
            (completed, 0, completed * 500, 12, None),
        )
        altered = req | {"decision": "original_only" if decision == "both" else "both"}
        self.assertEqual(self.action(original, "restore", **altered).status_code, 409)

    def test_only_original(self) -> None:
        """Only the original debit settles."""
        self.check_choice("original_only", ("pending", "voided"), 12)

    def test_only_replacement(self) -> None:
        """Only the replacement settles; the decision still has a durable audit entry."""
        self.check_choice("replacement_only", ("voided", "pending"), 12)

    def test_both_real_payments(self) -> None:
        """Two real debits retain the target while increasing actual progress to thirteen."""
        self.check_choice("both", ("pending", "pending"), 13)

    def test_restore_cycles_and_automatic_snapshot_rebuild(self) -> None:
        """A restore keeps the original ID and date and never restarts the plan."""
        self.enterContext(patch("snapshots.ranges.rebuild_through", return_value=self.fri))
        original = self.debit(self.mon)
        first = self.action(original, "void").json()
        self.assertEqual(
            self.action(original, "void").json()["restorable_void_id"], first["restorable_void_id"]
        )
        self.assertEqual(original.status_changes.count(), 1)
        AssetPrice.objects.create(asset=self.asset, date=self.mon, kind="nav", price=10)
        settle_day(self.user, self.mon)
        self.plan.status = "paused"
        self.plan.save()
        req = {"void_id": first["restorable_void_id"]}
        restored = self.action(original, "restore", **req).json()
        self.assertEqual(
            (restored["id"], restored["amount"], restored["confirm_date"], restored["status"]),
            (original.pk, "500.00", None, "pending"),
        )
        self.assertEqual(self.action(original, "restore", **req).json(), restored)
        self.assertEqual(original.status_changes.count(), 2)
        row = self.client.get(reverse("sips:plan-list")).json()["results"][0]
        self.assertEqual(
            (row["pending_count"], row["confirmed_count"], row["status"]), (1, 11, "paused")
        )
        snap = DailySnapshot.objects.get(user=self.user, date=self.mon)
        self.assertEqual(snap.in_transit, 0)
        self.assertEqual(restored["recalculate_ranges"][0]["from_date"], str(self.mon))
        run_rebuild(self.user.pk)
        snap.refresh_from_db()
        self.assertEqual(snap.in_transit, 500)
        second = self.action(original, "void").json()
        self.assertNotEqual(second["restorable_void_id"], req["void_id"])
        self.assertEqual(self.action(original, "restore", **req).status_code, 409)
        self.assertEqual(
            self.action(original, "restore", void_id=second["restorable_void_id"]).status_code, 200
        )

    def test_confirmed_replacement_and_stale_review(self) -> None:
        """A stale review exposes both latest rows and must be explicitly resubmitted."""
        original, replacement, data = self.pair()
        self.post(replacement, confirm_date=self.wed, shares=50, nav=10)
        req = data | {"decision": "original_only"}
        stale = self.action(original, "restore", **req)
        self.assertEqual(stale.status_code, 409)
        self.assertEqual(stale.json()["replacement"]["status"], "confirmed")
        self.assertEqual(SIPReconciliation.objects.count(), 0)
        sale = self.order("sell", shares=700, trade_date=self.thu)
        current = req | {"replacement_version": stale.json()["replacement"]["version"]}
        shortage = self.action(original, "restore", **current)
        self.assertEqual(shortage.status_code, 409)
        self.assertEqual(Decimal(shortage.json()["shortfall"]), 50)
        self.assertEqual(SIPReconciliation.objects.count(), 0)
        self.assertEqual(original.status_changes.count(), 1)
        self.action(sale, "void")
        self.assertEqual(self.action(original, "restore", **current).status_code, 200)
        self.assertEqual(self.holdings(self.thu)[:2], (650, 650))
        self.assertEqual(load_ledger(self.user, self.mon).in_transit, 500)
        self.plan.refresh_from_db()
        self.assertEqual(self.plan.status, "ended")

    def test_history_shortfall_open_and_settled(self) -> None:
        """Friday's 100 cannot cover Wednesday's reservation, before or after a fill."""
        self.plan.transactions.all().delete()
        order = Transaction.objects.get(type="opening_balance")
        order.type = "buy"
        order.confirm_date, order.confirmed_amount = order.trade_date, order.amount
        order.save()
        sale = self.order("sell", shares=80, trade_date=self.wed)
        self.order("buy", shares=100, amount=1000, trade_date=self.fri, status="confirmed")
        for settled in (False, True):
            if settled:
                self.assertEqual(
                    self.post(sale, shares=80, nav=10, fee=0, confirm_date=self.thu).status_code,
                    200,
                )
            denied = self.action(order, "void")
            self.assertEqual(denied.status_code, 409)
            self.assertEqual(
                (
                    int(denied.json()["transaction_id"]),
                    denied.json()["trade_date"],
                    Decimal(denied.json()["shortfall"]),
                ),
                (sale.pk, str(self.wed), 80),
            )
            self.assertEqual(order.status_changes.count(), 0)
            self.assertEqual(Transaction.objects.exclude(status="voided").count(), 3)
        self.assertEqual(self.action(sale, "void").status_code, 200)
        self.assertEqual(sale.receipts.count(), 1)
        self.assertEqual(self.holdings(self.fri)[:2], (200, 200))

    def test_transfer_pair_and_destination_shortfall(self) -> None:
        """Both legs roll back together and retries via either leg are idempotent."""
        group = uuid4()
        dest = UserChannel.objects.create(user=self.user, name="目标")
        with transaction.atomic():
            out = self.order(
                "transfer_out", amount=0, shares=-80, status="confirmed", transfer_group=group
            )
            inc = self.order(
                "transfer_in",
                amount=0,
                shares=80,
                status="confirmed",
                transfer_group=group,
                channel=dest,
            )
        sale = self.order("sell", trade_date=self.wed, shares=80, channel=dest)
        rejected = self.action(out, "void")
        self.assertEqual(rejected.status_code, 409)
        self.assertEqual(int(rejected.json()["transaction_id"]), sale.pk)
        self.assertEqual(
            Transaction.objects.filter(transfer_group=group, status="confirmed").count(), 2
        )
        self.action(sale, "void")
        result = self.action(out, "void").json()
        self.assertEqual(
            [(r["id"], r["status"]) for r in result], [(out.pk, "voided"), (inc.pk, "voided")]
        )
        self.assertEqual(self.action(inc, "void").status_code, 200)
        self.assertEqual(self.action(out, "void").status_code, 200)
        self.assertEqual(out.status_changes.count(), 1)
        self.assertEqual(inc.status_changes.count(), 1)

    def test_ownership_and_ineligible_history(self) -> None:
        """Deny failed, unproven, confirmed-before-void, foreign, and anonymous writes."""
        original = self.debit(self.mon)
        self.post(original, confirm_date=self.wed, shares=50, nav=10)
        self.action(original, "void")
        self.assertIsNone(original.restorable_void_id())
        change = original.status_changes.get()
        self.assertEqual(self.action(original, "restore", void_id=change.pk).status_code, 404)
        self.client.logout()
        self.assertEqual(self.action(original, "void").status_code, 403)
        open_page(self.client, User.objects.create_user("elsewhere", email="else@example.invalid"))
        for name in ("restore", "void"):
            self.assertEqual(self.action(original, name, void_id=change.pk).status_code, 404)

    def test_reconciliation_rejects_unrelated_or_incomplete_reviews(self) -> None:
        """A submitted ID cannot substitute a different occupied slot or another user's debit."""
        original, _, data = self.pair()
        other = self.plan.transactions.filter(status="confirmed").first()
        assert other
        for extra in ({"replacement_id": other.pk}, {"original_version": str(other.updated_at)}):
            denied = self.action(original, "restore", **(data | {"decision": "both"} | extra))
            self.assertEqual(denied.status_code, 409)
            self.assertEqual(denied.json()["replacement"]["id"], data["replacement_id"])
        self.assertEqual(
            self.action(original, "restore", void_id=data["void_id"], decision="both").status_code,
            400,
        )
        self.assertEqual(original.status_changes.count(), 1)
        self.assertEqual(SIPReconciliation.objects.count(), 0)

    def test_failed_and_unproven_original_stay_closed(self) -> None:
        """Failure and a historical void without a proven original status are terminal."""
        failed = self.debit(self.mon)
        self.assertEqual(self.post(failed, outcome="failed", failed_on=self.tue).status_code, 200)
        self.assertEqual(self.action(failed, "void").status_code, 409)
        unverified = self.debit(self.tue)
        Transaction.objects.filter(pk=unverified.pk).update(status="voided")
        result = self.action(unverified, "void").json()
        self.assertIsNone(result["restorable_void_id"])
        self.assertEqual(self.action(unverified, "restore", void_id=1).status_code, 404)

    def test_restore_races_plan_linked_debit(self) -> None:
        """An independent backfill and plain restore can reserve the last slot only once."""
        original = self.debit(self.mon)
        void_id = self.action(original, "void").json()["restorable_void_id"]
        requests = [
            (reverse("transactions:restore", args=[original.pk]), {"void_id": void_id}),
            (
                reverse("transactions:list"),
                {
                    "type": "buy",
                    "venue": "otc",
                    "amount": 500,
                    "trade_date": str(self.tue),
                    "sip_plan_id": self.plan.pk,
                    "asset_code": self.asset.code,
                    "channel_id": self.bank.pk,
                },
            ),
        ]
        statuses = self.race_writes(requests)
        self.assertIn(statuses, ([200, 409], [201, 409]))
        self.assertEqual(self.plan.transactions.filter(status="pending").count(), 1)
        self.assertEqual(SIPReconciliation.objects.count(), 0)

    def race_writes(self, requests: list[tuple[str, dict[str, Any]]]) -> list[int]:
        """Start independent authenticated requests on two PostgreSQL connections."""
        barrier = Barrier(len(requests))

        def submit(request: tuple[str, dict[str, Any]]) -> int:
            url, data = request
            try:
                client = Client()
                open_page(client, self.user)
                barrier.wait(timeout=5)
                return client.post(url, data, content_type="application/json").status_code
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=len(requests)) as workers:
            return sorted(workers.map(submit, requests))

    def check_live_occupant(
        self,
        original: Transaction,
        void_id: int,
        live: Transaction,
    ) -> dict[str, Any]:
        """Read the actual slot owner and its current version through the restore endpoint."""
        conflict = self.action(original, "restore", void_id=void_id)
        self.assertEqual(conflict.status_code, 409)
        review = conflict.json()
        self.assertTrue(review["can_reconcile"], review)
        self.assertEqual(review["replacement"]["id"], live.pk)
        return dict(
            void_id=void_id,
            replacement_id=live.pk,
            original_version=review["original"]["version"],
            replacement_version=review["replacement"]["version"],
            client_request_id=str(uuid4()),
        )

    def chain(self, terminal: str) -> None:
        """Preserve A to B, resolve C, and record A versus C on the final statement."""
        original, first, old = self.pair()
        if terminal == "voided":
            self.assertEqual(self.action(first, "void").status_code, 200)
        else:
            self.assertEqual(
                self.post(first, outcome="failed", failed_on=self.wed).status_code, 200
            )
        live = self.debit(self.thu)
        data = self.check_live_occupant(original, old["void_id"], live)
        stale = self.action(original, "restore", **(old | {"decision": "original_only"}))
        self.assertEqual(stale.status_code, 409)
        self.assertEqual(stale.json()["replacement"]["id"], live.pk)
        self.assertEqual(SIPReconciliation.objects.count(), 0)
        req = data | {"decision": "original_only"}
        result = self.action(original, "restore", **req)
        self.assertEqual(result.status_code, 200, result.content)
        self.assertEqual(self.action(original, "restore", **req).json(), result.json())
        release = original.status_changes.get(pk=old["void_id"])
        self.assertEqual(release.replacement_id, first.pk)
        self.assertEqual(first.status_changes.get(new_status=terminal).replacement_id, live.pk)
        self.assertEqual(release.reconciliation.reviewed_replacement_id, live.pk)
        with self.assertRaises(RestrictedError):
            live.delete()
        middle = self.client.get(reverse("transactions:detail", args=[first.pk])).json()
        self.assertEqual(middle["reconciliations"], [])
        for order, next_order in ((original, first), (first, live)):
            history = self.client.get(reverse("transactions:detail", args=[order.pk])).json()[
                "status_changes"
            ]
            self.assertEqual(
                [row["replacement_id"] for row in history if row["replacement_id"]],
                [next_order.pk],
            )
        for order in (original, live):
            detail = self.client.get(reverse("transactions:detail", args=[order.pk])).json()
            self.assertEqual(detail["reconciliations"][0]["replacement_id"], live.pk)
        original.refresh_from_db()
        first.refresh_from_db()
        live.refresh_from_db()
        self.assertEqual(
            (original.status, first.status, live.status), ("pending", terminal, "voided")
        )
        self.assertEqual(self.plan.transactions.filter(status="pending").count(), 1)

    def test_successive_voided_replacement(self) -> None:
        """The first void's slot survives a second void and another debit."""
        self.chain("voided")

    def test_failed_replacement_frees_same_slot(self) -> None:
        """A zero-fill failure frees the slot previously occupied by the first replacement."""
        self.chain("failed")

    def test_backdated_replacement_snapshot_interval(self) -> None:
        """A later booking with an earlier actual date consumes the released slot."""
        self.enterContext(patch("snapshots.ranges.rebuild_through", return_value=self.thu))
        original = self.debit(self.thu)
        void_id = self.action(original, "void").json()["restorable_void_id"]
        live = self.debit(self.mon)
        for day in (self.mon, self.thu):
            AssetPrice.objects.create(asset=self.asset, date=day, kind="nav", price=10)
            settle_day(self.user, day)
        data = self.check_live_occupant(original, void_id, live)
        result = self.action(original, "restore", **(data | {"decision": "original_only"}))
        self.assertEqual(result.status_code, 200)
        self.assertEqual(
            result.json()["recalculate_ranges"],
            [{"from_date": str(self.mon), "to_date": str(self.thu)}],
        )

    def test_plain_restore_uses_another_release(self) -> None:
        """After A's old slot passed to C, restoring A consumes the actual B vacancy."""
        self.plan.transactions.filter(trade_date=self.mon - timedelta(days=11)).delete()
        a, b = self.debit(self.mon), self.debit(self.tue)
        aid = self.action(a, "void").json()["restorable_void_id"]
        c = self.debit(self.wed)
        bid = self.action(b, "void").json()["restorable_void_id"]
        self.assertEqual(self.action(a, "restore", void_id=aid).status_code, 200)
        req = self.check_live_occupant(b, bid, a)
        self.assertEqual(
            self.action(b, "restore", **(req | {"decision": "replacement_only"})).status_code, 200
        )
        self.assertEqual(a.status_changes.get(pk=aid).replacement_id, c.pk)
        self.assertEqual(b.status_changes.get(pk=bid).replacement_id, a.pk)

    def test_unlimited_release_does_not_identify_a_later_counted_payment(self) -> None:
        """Changing a plan's target does not make an unrelated payment a replacement."""
        self.plan.end_type = "unlimited"
        self.plan.end_count = None
        self.plan.save()
        original = self.debit(self.mon)
        void_id = self.action(original, "void").json()["restorable_void_id"]
        self.assertIsNone(original.status_changes.get(pk=void_id).quota_slot)
        self.plan.end_type = "by_count"
        self.plan.end_count = 12
        self.plan.save()
        self.debit(self.tue)
        result = self.action(original, "restore", void_id=void_id)
        self.assertEqual(result.status_code, 409)
        self.assertIsNone(result.json()["replacement"])
        self.assertEqual(result.json()["candidates"], [])
        self.assertFalse(result.json()["can_reconcile"])

    def test_verified_overage_requires_fresh_review_after_another_void(self) -> None:
        """Both roles can be voided again; only explicit fresh consent returns the count to 13."""
        original, other, old = self.pair()
        old["decision"] = "both"
        self.assertEqual(self.action(original, "restore", **old).status_code, 200)
        for order, partner in ((original, other), (other, original)):
            void_id = self.action(order, "void").json()["restorable_void_id"]
            self.assertIsNotNone(void_id)
            self.assertEqual(
                self.plan.transactions.filter(status__in=["pending", "confirmed"]).count(), 12
            )
            req = self.check_live_occupant(order, void_id, partner) | {"decision": "both"}
            self.assertEqual(self.action(order, "restore", **req).status_code, 200)
            self.assertEqual(self.action(order, "restore", **req).status_code, 200)
            self.assertEqual(
                self.plan.transactions.filter(status__in=["pending", "confirmed"]).count(), 13
            )
        self.assertEqual(SIPReconciliation.objects.count(), 3)
        self.assertEqual(self.plan.end_count, 12)

    def test_removing_overage_does_not_take_a_later_real_vacancy(self) -> None:
        """After 13→12→11, the next debit takes the second release's slot."""
        a, b, old = self.pair()
        self.assertEqual(self.action(a, "restore", **(old | {"decision": "both"})).status_code, 200)
        aid = self.action(a, "void").json()["restorable_void_id"]
        bid = self.action(b, "void").json()["restorable_void_id"]
        c = self.debit(self.thu)
        self.assertEqual(a.status_changes.get(pk=aid).replacement_id, None)
        self.assertEqual(b.status_changes.get(pk=bid).replacement_id, c.pk)
        req = self.check_live_occupant(a, aid, c)
        self.assertEqual(
            self.action(a, "restore", **(req | {"decision": "replacement_only"})).status_code, 200
        )

    def swapped_pair(self) -> tuple[Transaction, Transaction]:
        """A/C were verified together, and B subsequently took C's slot."""
        a, b, req = self.pair()
        vb = self.action(b, "void").json()["restorable_void_id"]
        c = self.debit(self.wed)
        for original, release, choice in [(a, req["void_id"], "both"), (b, vb, "original_only")]:
            data = self.check_live_occupant(original, release, c)
            self.assertEqual(
                self.action(original, "restore", **(data | {"decision": choice})).status_code, 200
            )
        return a, b

    def check_swapped_pair(self, original: Transaction, partner: Transaction) -> None:
        """Reconfirm the two currently occupied slots, whichever role was accidentally voided."""
        void_id = self.action(original, "void").json()["restorable_void_id"]
        req = self.check_live_occupant(original, void_id, partner) | {"decision": "both"}
        self.assertEqual(self.action(original, "restore", **req).status_code, 200)
        self.assertEqual(self.action(original, "restore", **req).status_code, 200)
        self.assertEqual(self.plan.transactions.filter(status="pending").count(), 2)
        self.assertEqual(SIPReconciliation.objects.count(), 3)

    def test_original_side_after_verified_slot_swap(self) -> None:
        """Re-void A and find B in the former C slot."""
        a, b = self.swapped_pair()
        self.check_swapped_pair(a, b)

    def test_replacement_side_after_verified_slot_swap(self) -> None:
        """Re-void B and find A, which still occupies the previously verified extra slot."""
        a, b = self.swapped_pair()
        self.check_swapped_pair(b, a)

    def review_partners(
        self, original: Transaction, release: int, partners: list[Transaction], decision: str
    ) -> None:
        """Check the exact allowed choices, then submit the first partner and replay the receipt."""
        response = self.action(original, "restore", void_id=release)
        self.assertEqual(response.status_code, 409, response.content)
        details = response.json()
        self.assertTrue(details["can_reconcile"], details)
        rows = [details["replacement"]] if details["replacement"] else details["candidates"]
        self.assertEqual({row["id"] for row in rows}, {item.pk for item in partners})
        selected = next(row for row in rows if row["id"] == partners[0].pk)
        req = dict(
            void_id=release,
            replacement_id=selected["id"],
            replacement_version=selected["version"],
            original_version=details["original"]["version"],
            decision=decision,
            client_request_id=str(uuid4()),
        )
        response = self.action(original, "restore", **req)
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(self.action(original, "restore", **req).json(), response.json())

    def verify_first_and_third(self) -> tuple[Transaction, Transaction, Transaction, int]:
        """Three actual debits shared one scheduled place, and A and C were verified together."""
        a, b, first = self.pair()
        vb = self.action(b, "void").json()["restorable_void_id"]
        c = self.debit(self.wed)
        self.review_partners(a, first["void_id"], [c], "both")
        return a, b, c, vb

    def test_standing_void_keeps_occupant_after_another_pair_is_reverified(self) -> None:
        """Rechecking A and C cannot invalidate B's still open and versioned review of C."""
        a, b, c, vb = self.verify_first_and_third()
        before = self.check_live_occupant(b, vb, c)
        vc = self.action(c, "void").json()["restorable_void_id"]
        self.review_partners(c, vc, [a], "both")
        after = self.check_live_occupant(b, vb, c)
        self.assertEqual(after["original_version"], before["original_version"])
        self.assertNotEqual(after["replacement_version"], before["replacement_version"])
        stale = self.action(b, "restore", **(before | {"decision": "both"}))
        self.assertEqual(stale.status_code, 409)
        self.review_partners(b, vb, [c], "both")

    def test_multiple_overages_retain_all_reviewed_partners_in_both_directions(self) -> None:
        """Reactivation against one partner retains every other partner and excludes other slots."""
        a, b, c, vb = self.verify_first_and_third()
        self.review_partners(b, vb, [c], "both")
        for order, partners in [(c, [b, a]), (a, [c]), (b, [c]), (c, [a, b])]:
            release = self.action(order, "void").json()["restorable_void_id"]
            self.review_partners(order, release, partners, "both")
        self.assertEqual(self.plan.transactions.filter(status="pending").count(), 3)

    def test_original_only_moves_prior_reviews_with_the_paid_transaction(self) -> None:
        """When C replaces B, old A/C evidence follows C's move into B's place from either side."""
        a, b, c, vb = self.verify_first_and_third()
        self.review_partners(b, vb, [c], "both")
        vc = self.action(c, "void").json()["restorable_void_id"]
        self.review_partners(c, vc, [b, a], "original_only")
        for order, partner in [(a, c), (c, a)]:
            release = self.action(order, "void").json()["restorable_void_id"]
            self.review_partners(order, release, [partner], "both")
        self.assertEqual(self.plan.transactions.filter(status="pending").count(), 2)

    def test_plain_restore_in_a_different_vacancy_preserves_prior_reviews(self) -> None:
        """A plain restore occupies the newly freed place and retains its own previous links."""
        self.plan.end_count = 13
        self.plan.save(update_fields=["end_count"])
        independent = self.debit(self.thu)
        a, b, c, vb = self.verify_first_and_third()
        vc = self.action(c, "void").json()["restorable_void_id"]
        vi = self.action(independent, "void").json()["restorable_void_id"]
        self.assertEqual(self.action(c, "restore", void_id=vc).status_code, 200)
        self.check_live_occupant(independent, vi, c)
        self.review_partners(b, vb, [c], "both")
        va = self.action(a, "void").json()["restorable_void_id"]
        self.review_partners(a, va, [c], "both")

    def test_voided_intermediate_payment_leaves_only_its_verified_paid_peer(self) -> None:
        """A/C and B/C have statements; if C departs, A can explicitly reconcile with B."""
        a, b, c, vb = self.verify_first_and_third()
        self.review_partners(b, vb, [c], "both")
        self.assertEqual(self.action(c, "void").status_code, 200)
        va = self.action(a, "void").json()["restorable_void_id"]
        self.review_partners(a, va, [b], "both")

    def test_independent_verified_pairs_in_one_plan_do_not_share_candidates(self) -> None:
        """Two genuinely separate, simultaneously over-target pairs keep their own evidence."""
        self.plan.end_count = 13
        self.plan.save(update_fields=["end_count"])
        a, x = self.debit(self.mon), self.debit(self.tue)
        va = self.action(a, "void").json()["restorable_void_id"]
        vx = self.action(x, "void").json()["restorable_void_id"]
        b, y = self.debit(self.wed), self.debit(self.thu)
        self.review_partners(a, va, [b], "both")
        self.review_partners(x, vx, [y], "both")
        for order, partner in [(b, a), (y, x), (a, b), (x, y)]:
            release = self.action(order, "void").json()["restorable_void_id"]
            self.review_partners(order, release, [partner], "both")

    def check_paid_chain(self, *, preview: bool) -> None:
        """Trace B → A → C through real bookings, verifying the two independent debits A/C."""
        b = self.debit(self.mon, amount=300)
        vb = self.action(b, "void").json()["restorable_void_id"]
        a = self.debit(self.tue, amount=400)
        va = self.action(a, "void").json()["restorable_void_id"]
        c = self.debit(self.wed, amount=500)
        self.review_partners(a, va, [c], "both")
        prior = SIPReconciliation.objects.get()
        before = dict(self.plan.slots.values_list("transaction_id", "slot"))
        self.assertEqual(before, {a.pk: prior.original_slot, c.pk: prior.replacement_slot})
        if preview:
            self.check_live_occupant(b, vb, c)
            self.assertEqual(dict(self.plan.slots.values_list("transaction_id", "slot")), before)
        vc = self.action(c, "void").json()["restorable_void_id"]
        self.review_partners(c, vc, [a], "both")
        req = self.check_live_occupant(b, vb, c) | {"decision": "original_only"}
        wrong = req | {"replacement_id": a.pk, "replacement_version": a.updated_at.isoformat()}
        rejected = self.action(b, "restore", **wrong)
        self.assertEqual(rejected.status_code, 409)
        self.assertEqual(rejected.json()["replacement"]["id"], c.pk)
        self.assertEqual(self.action(b, "restore", **req).status_code, 200)
        prior.refresh_from_db()
        self.assertEqual(prior.reviewed_replacement_id, c.pk)
        self.assertNotEqual(prior.original_slot, prior.replacement_slot)
        self.assertEqual(b.status_changes.get(pk=vb).replacement_id, a.pk)
        actual = list(
            self.plan.transactions.filter(pk__in=[a.pk, b.pk, c.pk])
            .order_by("trade_date")
            .values_list("status", "amount")
        )
        self.assertEqual(actual, [("pending", 300), ("pending", 400), ("voided", 500)])

    def test_verified_payments_after_open_review(self) -> None:
        """A prior conflict preview and closing it preserve the same paid counterpart."""
        self.check_paid_chain(preview=True)

    def test_verified_payments_before_any_preview(self) -> None:
        """The first mutation retains the verified pair without relying on a client preflight."""
        self.check_paid_chain(preview=False)

    def test_competing_statements(self) -> None:
        """Two PostgreSQL connections reviewing one slot commit exactly one statement."""
        original, _, data = self.pair()
        url = reverse("transactions:restore", args=[original.pk])
        requests = [
            (url, data | {"decision": choice, "client_request_id": str(uuid4())})
            for choice in ["original_only", "both"]
        ]
        self.assertEqual(self.race_writes(requests), [200, 409])
        self.assertEqual(SIPReconciliation.objects.count(), 1)
