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
from market_data.calendar import SHANGHAI
from market_data.models import Asset, AssetPrice
from sips.models import SIPPlan
from snapshots.models import DailySnapshot
from snapshots.returns import REASON_TRANSFER
from transactions.models import Transaction


class InstallmentReplayTests(TransactionTestCase):
    """定投实扣只记一次，确认和跨渠道转移能在持仓与历史日结中一致重放。"""

    def setUp(self) -> None:
        """准备三个估值日的行情和一期定投计划。"""
        self.owner = User.objects.create_user("investor", email="investor@example.test")
        self.client.force_login(self.owner)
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
        return list(DailySnapshot.objects.filter(user=self.owner).order_by("date"))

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
        pending = self.rebuild()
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
        paid, bought, moved, final = self.rebuild()
        self.assertEqual((paid.in_transit, bought.in_transit, bought.daily_gain), (500, 0, 40))
        self.assertEqual((moved.daily_gain, moved.daily_gain_reason), (None, REASON_TRANSFER))
        self.assertEqual(
            (final.total_market_value, final.remaining_cost, final.holding_gain, final.daily_gain),
            (520, 400, 120, 40),
        )
        self.assertEqual(first["totals"]["market_value"], str(final.total_market_value))
        self.assertEqual(first["totals"]["holding_gain"], str(final.holding_gain))
        self.assertEqual([s.pk for s in self.rebuild()], [s.pk for s in pending])
