"""跨应用验证定投扣款、转移、持仓估值与日结的同一份交易事实。"""

from datetime import date, datetime
from io import StringIO
from typing import Any
from unittest.mock import patch
from uuid import uuid4

from django.contrib.auth.models import User
from django.core.management import call_command
from django.test import TransactionTestCase
from django.urls import reverse

from channels.models import UserChannel
from core.tests.clients import open_page
from market_data.calendar import SHANGHAI
from market_data.models import Asset, AssetPrice
from sips.models import SIPPlan, SIPReconciliation, SIPSlotOccupancy
from snapshots.models import DailySnapshot
from snapshots.returns import REASON_TRANSFER
from transactions.models import Transaction


class InstallmentReplayTests(TransactionTestCase):
    """定投实扣只记一次，确认和跨渠道转移能在持仓与历史日结中一致重放。"""

    def setUp(self) -> None:
        """准备三个估值日的行情和一期定投计划。"""
        self.enterContext(
            patch("snapshots.ranges.rebuild_through", return_value=date(2026, 11, 20))
        )
        self.owner = User.objects.create_user("investor", email="investor@example.test")
        open_page(self.client, self.owner)
        self.asset = Asset.objects.create(code="PLAN", name="测试指数", type="index")
        self.origin = UserChannel.objects.create(user=self.owner, name="银行")
        self.target = UserChannel.objects.create(user=self.owner, name="基金平台")
        for day, nav in [(18, 11), (19, 12), (20, 13)]:
            AssetPrice.objects.create(
                asset=self.asset, date=date(2026, 11, day), kind="nav", price=nav
            )
        self.plan = SIPPlan.objects.create(
            user=self.owner,
            channel=self.origin,
            asset=self.asset,
            amount=500,
            frequency="weekly",
            deduction_day=2,
            start_date=date(2026, 11, 17),
            end_type="by_count",
            end_count=1,
        )

    def rebuild(self) -> list[DailySnapshot]:
        """用公开接口按日重算整段历史，避免在测试中直接改快照。"""
        response = self.client.post(
            reverse("snapshots:recalculate"),
            {"from_date": "2026-11-17", "to_date": "2026-11-20"},
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(response.json()["skipped"], [])
        return list(self.owner.snapshots.filter(baseline_only=False).order_by("date"))

    def finish_rebuild(self, first: str) -> list[DailySnapshot]:
        """Run the committed queue deterministically, without submitting a manual range."""
        url = reverse("snapshots:rebuild-status")
        state = self.client.get(url).json()
        self.assertEqual(state["status"], "pending")
        self.assertEqual(state["ranges"], [{"from_date": first, "to_date": "2026-11-20"}])
        call_command("rebuild_snapshots")
        self.assertEqual(self.client.get(url).json()["status"], "idle")
        return list(self.owner.snapshots.filter(baseline_only=False).order_by("date"))

    def positions(self, page: int) -> dict[str, Any]:
        """当前持仓与重算区间最后一天使用相同的报价。"""
        close = datetime(2026, 11, 20, 23, 55, tzinfo=SHANGHAI)
        with patch("portfolio.views.overview.timezone.now", return_value=close):
            response = self.client.get(
                reverse("portfolio:position-list"), {"group": "channel", "page": str(page)}
            )
        self.assertEqual(response.status_code, 200, response.content)
        return response.json()

    def test_partial_confirmation_and_transfer(self) -> None:
        """扣款 500，实际确认 400 元 40 份，转出 10 份后原渠道保留 300 元成本。"""
        for _ in range(2):
            call_command("generate_sip_orders", "--date", "2026-11-17", stdout=StringIO())
        order = self.plan.transactions.get()
        self.assertEqual(order.installment_slot.plan, self.plan)
        self.assertEqual(order.source, Transaction.Source.SIP)
        self.assertFalse(DailySnapshot.objects.exists())
        pending = self.finish_rebuild("2026-11-17")
        self.assertEqual(self.owner.snapshots.get(baseline_only=True).date, date(2026, 11, 16))
        self.assertEqual(pending[0].daily_gain, 0)
        self.assertEqual([s.in_transit for s in pending], [500] * 4)
        confirmed = self.client.post(
            reverse("transactions:confirm", args=[order.pk]),
            {"confirmed_amount": 400, "shares": 40, "nav": 10, "confirm_date": "2026-11-18"},
            content_type="application/json",
        )
        self.assertEqual(confirmed.status_code, 200, confirmed.content)
        self.assertEqual(confirmed.json()["refund_amount"], "100.00")
        self.assertEqual(
            confirmed.json()["recalculate_ranges"],
            [{"from_date": "2026-11-18", "to_date": "2026-11-20"}],
        )
        transfer = {
            "asset_code": self.asset.code,
            "from_channel_id": self.origin.pk,
            "to_channel_id": self.target.pk,
            "from_venue": "otc",
            "to_venue": "otc",
            "trade_date": "2026-11-19",
            "shares": "10",
            "client_request_id": str(uuid4()),
        }
        for status in (201, 200):
            reply = self.client.post(
                reverse("transactions:transfer"), transfer, content_type="application/json"
            )
            self.assertEqual(reply.status_code, status, reply.content)
            self.assertEqual([t["amount"] for t in reply.json()], ["100.00", "100.00"])
        self.assertEqual(Transaction.objects.count(), 3)
        plan = self.client.get(reverse("sips:plan-list")).json()["results"][0]
        self.assertEqual(
            (plan["status"], plan["confirmed_count"], plan["total_invested"]),
            ("ended", 1, "400.00"),
        )
        first, second = self.positions(1), self.positions(2)
        self.assertEqual(first["count"], 2)
        self.assertEqual(first["totals"], second["totals"])
        rows = first["results"] + second["results"]
        self.assertEqual(
            {r["channel_id"]: (r["shares"], r["remaining_cost"]) for r in rows},
            {self.origin.pk: ("30.0000", "300.00"), self.target.pk: ("10.0000", "100.00")},
        )
        paid, bought, moved, final = self.finish_rebuild("2026-11-18")
        self.assertEqual((paid.in_transit, bought.in_transit, bought.daily_gain), (500, 0, 40))
        self.assertEqual((moved.daily_gain, moved.daily_gain_reason), (None, REASON_TRANSFER))
        self.assertEqual(
            (final.total_market_value, final.remaining_cost, final.holding_gain, final.daily_gain),
            (520, 400, 120, 40),
        )
        self.assertEqual(first["totals"]["market_value"], str(final.total_market_value))
        self.assertEqual(first["totals"]["holding_gain"], str(final.holding_gain))
        self.assertEqual([s.pk for s in self.rebuild()], [s.pk for s in pending])

        # The transferred units no longer exist on the source side if its purchase is undone.
        # Both the status change and release of the SIP slot must roll back together.
        slot = order.installment_slot.slot
        rejected = self.client.post(reverse("transactions:void", args=[order.pk]))
        self.assertEqual(rejected.status_code, 409, rejected.content)
        order.refresh_from_db()
        self.assertEqual(order.status, Transaction.Status.CONFIRMED)
        self.assertEqual(order.installment_slot.slot, slot)
        self.assertFalse(order.status_changes.exists())
        self.assertEqual(
            self.client.get(reverse("snapshots:rebuild-status")).json()["status"], "idle"
        )
        self.assertEqual(self.positions(1)["totals"], first["totals"])
        self.assertEqual(self.rebuild()[-1].remaining_cost, final.remaining_cost)

    def test_restored_debit_rebuilds_after_reconciliation(self) -> None:
        """原笔恢复后，补位名额、现金在途、持仓与日结只体现真实的一笔实扣。"""
        call_command("generate_sip_orders", "--date", "2026-11-17", stdout=StringIO())
        order = self.plan.transactions.get()
        slot = order.installment_slot.slot
        self.finish_rebuild("2026-11-17")
        void = self.client.post(reverse("transactions:void", args=[order.pk]))
        self.assertEqual(void.status_code, 200, void.content)
        void_id = void.json()["restorable_void_id"]
        self.assertFalse(SIPSlotOccupancy.objects.filter(transaction=order).exists())
        self.assertEqual([s.in_transit for s in self.finish_rebuild("2026-11-17")], [0] * 4)
        replacement = self.client.post(
            reverse("transactions:list"),
            {
                "type": "buy",
                "venue": "otc",
                "amount": 600,
                "trade_date": "2026-11-18",
                "sip_plan_id": self.plan.pk,
                "asset_code": self.asset.code,
                "channel_id": self.origin.pk,
            },
            content_type="application/json",
        )
        self.assertEqual(replacement.status_code, 201, replacement.content)
        replacement_id = replacement.json()["id"]
        self.assertEqual(SIPSlotOccupancy.objects.get(transaction_id=replacement_id).slot, slot)
        before = self.finish_rebuild("2026-11-18")
        self.assertEqual([day.in_transit for day in before], [0, 600, 600, 600])

        url = reverse("transactions:restore", args=[order.pk])
        review = self.client.post(url, {"void_id": void_id}, content_type="application/json")
        self.assertEqual(review.status_code, 409)
        pair = review.json()
        self.assertTrue(pair["can_reconcile"])
        self.assertEqual(pair["replacement"]["id"], replacement_id)
        decision = {
            "decision": "original_only",
            "void_id": void_id,
            "replacement_id": replacement_id,
            "original_version": pair["original"]["version"],
            "replacement_version": pair["replacement"]["version"],
            "client_request_id": str(uuid4()),
        }
        restored = self.client.post(url, decision, content_type="application/json")
        self.assertEqual(restored.status_code, 200, restored.content)
        self.assertEqual(
            restored.json()["recalculate_ranges"],
            [{"from_date": "2026-11-17", "to_date": "2026-11-20"}],
        )
        self.assertEqual(SIPSlotOccupancy.objects.get(plan=self.plan, slot=slot).transaction, order)
        self.assertEqual(self.plan.transactions.get(pk=replacement_id).status, "voided")
        self.assertEqual(
            list(
                DailySnapshot.objects.filter(user=self.owner, baseline_only=False)
                .order_by("date")
                .values_list("in_transit", flat=True)
            ),
            [0, 600, 600, 600],
        )
        self.assertEqual([day.in_transit for day in self.finish_rebuild("2026-11-17")], [500] * 4)
        booked = self.client.post(
            reverse("transactions:confirm", args=[order.pk]),
            {
                "confirm_date": "2026-11-18",
                "shares": 50,
                "nav": 10,
                "version": restored.json()["version"],
            },
            content_type="application/json",
        )
        self.assertEqual(booked.status_code, 200, booked.content)
        # An acknowledgement lost before confirmation still replays the original receipt.
        retry = self.client.post(url, decision, content_type="application/json")
        self.assertEqual(retry.json(), restored.json())
        self.assertEqual(SIPReconciliation.objects.count(), 1)
        projected = self.positions(1)
        self.assertEqual(projected["count"], 1)
        self.assertEqual(projected["results"][0]["shares"], "50.0000")
        settled = self.finish_rebuild("2026-11-18")
        self.assertEqual([day.in_transit for day in settled], [500, 0, 0, 0])
        self.assertEqual(settled[-1].total_market_value, 650)
        self.assertEqual(settled[-1].remaining_cost, 500)
        self.assertEqual(projected["totals"]["market_value"], str(settled[-1].total_market_value))
        self.assertEqual([day.pk for day in settled], [day.pk for day in before])

    def test_stale_tab_cannot_access_or_rebuild_another_ledger(self) -> None:
        """旧标签页再次请求时，浏览器会话可能已切换到另一账号。"""
        other = User.objects.create_user("second", email="second@example.test")
        open_page(self.client, other)
        headers = {"X-User-Id": str(self.owner.pk)}
        dates = {"from_date": "2026-11-17", "to_date": "2026-11-20"}
        for endpoint in (
            "transactions:list",
            "transactions:holding-options",
            "sips:plan-list",
            "portfolio:position-list",
            "portfolio:summary",
            "snapshots:list",
            "snapshots:rebuild-status",
        ):
            with self.subTest(endpoint=endpoint):
                response = self.client.get(reverse(endpoint), headers=headers)
                self.assertEqual(response.status_code, 403)
        response = self.client.post(
            reverse("snapshots:recalculate"),
            dates,
            content_type="application/json",
            headers=headers,
        )
        self.assertEqual(response.status_code, 403)
        self.assertFalse(DailySnapshot.objects.exists())
        current = {"X-User-Id": str(other.pk)}
        response = self.client.get(reverse("portfolio:summary"), headers=current)
        self.assertEqual(response.status_code, 200)

    def test_redemption_releases_change_availability_but_only_fills_change_snapshots(self) -> None:
        """定投成交后，赎回申请只占可用份额，快照应从真实成交日重算。"""
        call_command("generate_sip_orders", "--date", "2026-11-17", stdout=StringIO())
        buy = self.plan.transactions.get()
        confirmed = self.client.post(
            reverse("transactions:confirm", args=[buy.pk]),
            {"confirm_date": "2026-11-18", "shares": 50, "nav": 10},
            content_type="application/json",
        )
        self.assertEqual(confirmed.status_code, 200, confirmed.content)
        frozen = self.finish_rebuild("2026-11-17")
        self.assertEqual(frozen[-1].total_market_value, 650)

        def apply(action: str, pk: int | None = None, **data: Any) -> dict[str, Any]:
            result = self.client.post(
                reverse("transactions:" + action, args=[pk] if pk else []),
                data,
                content_type="application/json",
            )
            self.assertEqual(result.status_code, 200 if pk else 201, result.content)
            return result.json()

        def reserve(shares: int = 30) -> dict[str, Any]:
            return apply(
                "list",
                type="sell",
                venue="otc",
                asset_code=self.asset.code,
                channel_id=self.origin.pk,
                shares=shares,
                trade_date="2026-11-18",
            )

        unfilled = reserve(20)
        self.assertEqual(self.positions(1)["results"][0]["available_shares"], "30.0000")
        failed = apply("confirm", unfilled["id"], outcome="failed", failed_on="2026-11-19")
        self.assertEqual(self.positions(1)["results"][0]["available_shares"], "50.0000")
        voided = apply("void", reserve()["id"])
        sale = reserve()
        self.assertEqual(
            self.client.get(reverse("snapshots:rebuild-status")).json()["status"], "idle"
        )
        fill = apply(
            "confirm",
            sale["id"],
            shares=10,
            nav=12,
            fee=0,
            confirm_date="2026-11-19",
            remainder_action="defer",
            version=sale["version"],
            client_request_id=str(uuid4()),
        )
        row = self.positions(1)["results"][0]
        self.assertEqual((row["shares"], row["available_shares"]), ("40.0000", "20.0000"))
        frozen[-1].refresh_from_db()
        self.assertEqual(frozen[-1].total_market_value, 650)
        settled = self.finish_rebuild("2026-11-19")
        self.assertEqual([s.net_inflow for s in settled], [500, 0, -120, 0])
        self.assertEqual(
            (settled[-1].total_market_value, settled[-1].remaining_cost, settled[-1].realized_gain),
            (520, 400, 20),
        )
        cancel = dict(
            outcome="cancel_remainder",
            cancelled_on="2026-11-20",
            client_request_id=str(uuid4()),
            version=fill["version"],
        )
        closed = apply("confirm", sale["id"], **cancel)
        self.assertEqual(apply("confirm", sale["id"], **cancel), closed)
        self.assertEqual(self.positions(1)["results"][0]["available_shares"], "40.0000")
        self.assertEqual(
            self.client.get(reverse("snapshots:rebuild-status")).json()["status"], "idle"
        )
        reversed_sale = apply("void", sale["id"])
        self.assertEqual(self.positions(1)["results"][0]["shares"], "50.0000")
        self.assertEqual(self.finish_rebuild("2026-11-19")[-1].total_market_value, 650)
        self.assertEqual(self.plan.transactions.get().pk, buy.pk)
        for event, receipt in (
            ("reserve", unfilled),
            ("fail", failed),
            ("void", voided),
            ("cancel", closed),
        ):
            with self.subTest(event=event):
                self.assertEqual(receipt["recalculate_ranges"], [])
        affected = [{"from_date": "2026-11-19", "to_date": "2026-11-20"}]
        self.assertEqual(fill["recalculate_ranges"], affected)
        self.assertEqual(reversed_sale["recalculate_ranges"], affected)
