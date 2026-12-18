"""定投列表在真实交易日历、历史产品公告、实扣流水及分页下的契约。"""

from datetime import UTC, date, datetime, timedelta
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch
from uuid import uuid4

from django.contrib.auth.models import User
from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from channels.models import UserChannel
from core.tests.clients import open_page
from market_data.models import Asset, AssetRule
from sips.models import SIPPlan
from sips.queries import usd_rate_dates
from sips.services.quota import quota_full
from sips.services.scheduler import generate
from transactions.domain.applications import expected_confirm_date
from transactions.domain.ledger import load_ledger
from transactions.models import Transaction, TransactionStatusChange


class SIPPlanListTests(TestCase):
    """通过已登录列表检查计划的真实原币金额、名额和排期。"""

    def setUp(self) -> None:
        """准备独立账本与普通境内基金。"""
        self.user = User.objects.create_user("sip-reader", email="sip-reader@example.test")
        open_page(self.client, self.user)
        self.url = reverse("sips:plan-list")
        self.asset = Asset.objects.create(code="SIP", name="指数基金", type="index")
        self.channel = UserChannel.objects.create(user=self.user, name="银行")

    def plan(self, **fields: Any) -> SIPPlan:
        """默认从 2026-11-16 周一开始，每周一扣 500。"""
        base = dict(
            user=self.user,
            asset=self.asset,
            channel=self.channel,
            start_date=date(2026, 11, 16),
            amount=500,
            frequency="weekly",
            deduction_day=1,
        )
        return SIPPlan.objects.create(**(base | fields))

    def order(self, plan: SIPPlan, day: date, status: str, **fields: Any) -> Transaction:
        """按实际扣款和确认结果准备场外定投。"""
        base = dict(
            user=plan.user,
            asset=plan.asset,
            channel=plan.channel,
            sip_plan=plan,
            trade_date=day,
            status=status,
            type="buy",
            venue="otc",
            source="sip",
            amount=500,
            shares=10 if status == "confirmed" else None,
        )
        values = base | fields
        if status == "confirmed":
            values.setdefault("confirm_date", day)
            values.setdefault("confirmed_amount", values["amount"])
        return Transaction.objects.create(**values)

    def rows(self, today: str, **query: Any) -> list[dict[str, Any]]:
        """在指定账本日期查询，当日的预计确认仍在正常等待期内。"""
        with patch(
            "sips.views.timezone",
            SimpleNamespace(localdate=lambda **_: date.fromisoformat(today)),
        ):
            response = self.client.get(self.url, query)
        self.assertEqual(response.status_code, 200)
        return response.json()["results"]

    def change(
        self, plan: SIPPlan, target: str, day: str, expected: int = 200, **headers: str
    ) -> dict[str, Any]:
        """Submit a lifecycle request with the chosen Shanghai business date."""
        with patch("sips.views.timezone") as clock:
            clock.localdate.return_value = date.fromisoformat(day)
            response = self.client.patch(
                reverse("sips:plan-update", args=[plan.pk]),
                {"status": target},
                content_type="application/json",
                headers=headers,
            )
        self.assertEqual(response.status_code, expected, response.content)
        return response.json()

    def test_pause_existing_order_resume_original_cycle_and_end(self) -> None:
        """Pausing preserves the debit. Two missed Mondays create no reservations or payments."""
        plan = self.plan(end_type="by_count", end_count=3)
        order = self.order(plan, plan.start_date, "pending", fee=0)
        before = plan.transactions.values().get()
        paused = self.change(plan, "paused", "2026-11-17")
        self.assertEqual((paused["pending_count"], paused["next_deduction_date"]), (1, None))
        self.assertEqual(plan.transactions.values().get(), before)
        self.assertEqual(load_ledger(self.user, plan.start_date).in_transit, 500)
        res = self.client.post(
            reverse("transactions:confirm", args=[order.pk]),
            {"confirm_date": "2026-11-18", "shares": 30, "nav": 10, "confirmed_amount": 300},
            content_type="application/json",
        )
        self.assertEqual(res.status_code, 200, res.content)
        before = plan.transactions.values().get()
        resumed = self.change(plan, "active", "2026-12-02")
        version = {"X-SIP-Plan-Version": paused["version"]}
        retry = self.change(plan, "active", "2026-12-03", **version)
        self.assertEqual(resumed, retry)
        plan.refresh_from_db()
        self.assertEqual(plan.last_resumed_on, date(2026, 12, 2))
        self.assertEqual(resumed["next_deduction_date"], "2026-12-07")
        self.assertEqual((resumed["confirmed_count"], resumed["pending_count"]), (1, 0))
        self.assertEqual(resumed["total_invested"], "300.00")
        self.change(plan, "ended", "2026-12-03", 409, **version)
        ended = self.change(plan, "ended", "2026-12-03")
        self.assertEqual((ended["status"], ended["next_deduction_date"]), ("ended", None))
        for target in ("active", "paused", "ended"):
            self.change(plan, target, "2026-12-03", 400, **version)
        self.assertEqual(plan.transactions.values().get(), before)
        self.assertEqual(plan.past_schedules.count(), 2)

    def test_resumption_on_due_day_and_same_day_paid_statement(self) -> None:
        """A Monday resumption skips today, while a real same-day payment can still settle."""
        plan = self.plan(status="paused", end_type="by_count", end_count=2)
        self.assertEqual(
            self.change(plan, "active", "2026-11-30")["next_deduction_date"], "2026-12-07"
        )
        payload = dict(
            asset_code=plan.asset.code,
            channel_id=plan.channel_id,
            sip_plan_id=plan.pk,
            venue="otc",
            type="buy",
            trade_date="2026-11-30",
            amount=500,
            client_request_id=str(uuid4()),
        )
        url = reverse("transactions:list")
        for status in (201, 200):
            res = self.client.post(url, payload, content_type="application/json")
            self.assertEqual(res.status_code, status, res.content)
        duplicate = self.client.post(
            url, payload | {"client_request_id": str(uuid4())}, content_type="application/json"
        )
        self.assertEqual(duplicate.status_code, 409)
        row = self.rows("2026-11-30")[0]
        self.assertEqual(
            (row["confirmed_count"], row["pending_count"], row["total_invested"]), (0, 1, "0.00")
        )
        self.assertEqual(load_ledger(self.user, date(2026, 11, 30)).in_transit, 500)
        self.change(plan, "paused", "2026-12-01")
        self.change(plan, "ended", "2026-12-01")
        res = self.client.post(
            reverse("transactions:confirm", args=[plan.transactions.get().pk]),
            {"confirm_date": "2026-12-01", "shares": 50, "nav": 10, "fee": 0},
            content_type="application/json",
        )
        self.assertEqual(res.status_code, 200, res.content)
        row = self.rows("2026-12-01")[0]
        self.assertEqual(
            (row["status"], row["confirmed_count"], row["total_invested"]), ("ended", 1, "500.00")
        )
        self.assertEqual(load_ledger(self.user, date(2026, 12, 1)).in_transit, 0)

    def test_resume_checks_actual_end_conditions_and_owner_under_lock(self) -> None:
        """Expiry and completed targets block recovery; pending bookings only reserve capacity."""
        target = self.plan(status="paused", end_type="by_count", end_count=1)
        order = self.order(target, target.start_date, "confirmed")
        self.change(target, "active", "2026-11-30", 400)
        order.status = "pending"
        order.confirm_date, order.confirmed_amount, order.shares = None, None, None
        order.save()
        self.assertIsNone(self.change(target, "active", "2026-11-30")["next_deduction_date"])
        dated = self.plan(status="paused", end_type="by_date", end_date=date(2026, 11, 30))
        self.change(dated, "active", "2026-12-01", 400)
        dated.refresh_from_db()
        self.assertIsNone(dated.last_resumed_on)
        self.assertIsNone(self.change(dated, "active", "2026-11-30")["next_deduction_date"])
        url = reverse("sips:plan-update", args=[dated.pk])
        bad = self.client.patch(
            url, {"status": "paused", "amount": 800}, content_type="application/json"
        )
        self.assertEqual(bad.status_code, 400)
        other = User.objects.create_user("other-status", email="other-status@example.test")
        open_page(self.client, other)
        self.change(dated, "ended", "2026-11-30", 404)
        dated.refresh_from_db()
        self.assertEqual((dated.status, dated.amount), ("active", 500))

    def test_calendar_notice_follows_shanghai_today_even_if_forecast_crosses_year(self) -> None:
        """即使服务器使用 UTC，上海跨入 2028 的周六当天也要提示，包括空筛选。"""
        self.plan(start_date=date(2028, 1, 1))
        with timezone.override("UTC"):
            for hour, minute, expired in ((15, 59, False), (16, 0, True)):
                instant = datetime(2027, 12, 31, hour, minute, tzinfo=UTC)
                with (
                    self.subTest(instant=instant),
                    patch("django.utils.timezone.now", return_value=instant),
                ):
                    open_page(self.client, self.user)
                    data = self.client.get(self.url).json()
                    self.assertIs(data["calendar_expired"], expired)
                    self.assertEqual(data["results"][0]["next_deduction_date"], "2028-01-03")
                    empty = self.client.get(self.url, {"asset_code": "EMPTY"}).json()
                    self.assertEqual(empty["results"], [])
                    self.assertIs(empty["calendar_expired"], expired)

    def test_filter_before_pagination_and_ownership(self) -> None:
        """归档渠道的暂停、结束计划均可翻页筛选，且不泄漏其他账本。"""
        with patch("sips.views.timezone.localdate", return_value=date(2027, 12, 31)):
            empty = self.client.get(self.url).json()
        self.assertEqual(
            empty,
            {
                "count": 0,
                "next": None,
                "previous": None,
                "results": [],
                "all_ended": False,
                "due_plan_count": 0,
                "calendar_expired": False,
            },
        )
        for _ in range(20):
            self.plan()
        target = Asset.objects.create(code="TARGET", type="index")
        channel = UserChannel.objects.create(user=self.user, name="归档", is_archived=True)
        paused = self.plan(asset=target, channel=channel, status="paused")
        ended = self.plan(asset=target, channel=channel, status="ended")
        self.plan(asset=target)
        other = User.objects.create_user("other-sip", email="other-sip@example.test")
        other_channel = UserChannel.objects.create(user=other, name="他人渠道")
        self.plan(user=other, channel=other_channel, asset=target)
        self.assertIn(paused.pk, [p["id"] for p in self.rows("2026-11-20", page=2)])
        query: dict[str, str | int] = {
            "asset_code": "TARGET",
            "channel_id": channel.pk,
            "page_size": 1,
        }
        first = self.client.get(self.url, query).json()
        self.assertEqual((first["count"], first["results"][0]["id"]), (2, paused.pk))
        self.assertEqual(self.client.get(first["next"]).json()["results"][0]["id"], ended.pk)
        self.assertEqual(
            self.client.get(self.url, {"channel_id": other_channel.pk}).json()["count"], 0
        )
        self.assertEqual(self.client.get(self.url, {"channel_id": "abc"}).status_code, 400)
        self.client.logout()
        self.assertEqual(self.client.get(self.url).status_code, 403)

    def test_all_ended_across_pages_after_last_live_plan_ends(self) -> None:
        """分页状态基于本次请求的全部匹配计划，分页、其他渠道和其他账本不干扰。"""
        live = self.plan()
        archive = UserChannel.objects.create(user=self.user, name="历史渠道")
        ended = self.plan(channel=archive, status="ended")
        other = User.objects.create_user("other-active", email="other-active@example.test")
        self.plan(user=other, channel=UserChannel.objects.create(user=other, name="他人"))
        second_page = {"page": 2, "page_size": 1}
        for state in ["active", "paused", "ended"]:
            live.status = state
            live.save(update_fields=["status"])
            page = self.client.get(self.url, second_page).json()
            self.assertEqual(page["results"][0]["id"], ended.pk)
            self.assertEqual(page["all_ended"], state == "ended")
            filtered = self.client.get(self.url, {"channel_id": archive.pk}).json()
            self.assertTrue(filtered["all_ended"])

    def test_sort_by_actual_execution_then_id_with_nulls_last(self) -> None:
        """同状态必须按实际扣款日排序，空排期居后，翻页仍稳定。"""
        paused = self.plan(status="paused")
        ended = self.plan(status="ended")
        full = self.plan(end_type="by_count", end_count=1)
        self.order(full, date(2026, 11, 16), "pending")
        later = self.plan(deduction_day=3)
        earlier = self.plan()
        tied = self.plan()
        rows = self.rows("2026-11-21")
        self.assertEqual(
            [row["id"] for row in rows],
            [
                earlier.pk,
                tied.pk,
                later.pk,
                full.pk,
                paused.pk,
                ended.pk,
            ],
        )
        self.assertEqual(
            [row["next_deduction_date"] for row in rows],
            ["2026-11-23", "2026-11-23", "2026-11-25", None, None, None],
        )

    def test_due_plan_count_before_pagination(self) -> None:
        """按筛选后的计划而非逾期交易数汇总，包括其他页的已结束计划。"""
        self.plan()
        paused = self.plan(status="paused")
        archive = UserChannel.objects.create(user=self.user, name="历史渠道")
        ended = self.plan(status="ended", channel=archive)
        for plan, day in [(paused, 16), (paused, 17), (ended, 18)]:
            paid = date(2026, 11, day)
            self.order(plan, paid, "pending", effective_application_date=paid)
        other = User.objects.create_user("other-due", email="other-due@example.test")
        other_plan = self.plan(
            user=other, channel=UserChannel.objects.create(user=other, name="外部")
        )
        self.order(other_plan, paid, "pending", effective_application_date=paid)
        with patch("sips.views.timezone") as clock:
            clock.localdate.return_value = date(2026, 11, 26)
            for page, due in [(1, 0), (2, 2), (3, 1)]:
                body = self.client.get(self.url, {"page_size": 1, "page": page}).json()
                self.assertEqual(
                    (body["due_plan_count"], body["results"][0]["due_unconfirmed"]), (2, due)
                )
            self.assertEqual(
                self.client.get(self.url, {"channel_id": archive.pk}).json()["due_plan_count"], 1
            )

    def test_only_actual_deductions_block_scheduled_and_manual_bookings(self) -> None:
        """普通流水即使有计划外键，也不应占用执行日或名额。"""
        day = date(2026, 11, 16)
        for automatic in (True, False):
            with self.subTest(automatic=automatic):
                plan = self.plan(end_type="by_count", end_count=1)
                self.order(plan, day, "pending", source="manual")
                row = next(r for r in self.rows(str(day)) if r["id"] == plan.pk)
                self.assertEqual(row["next_deduction_date"], str(day))
                payload = dict(
                    asset_code=plan.asset.code,
                    channel_id=plan.channel_id,
                    sip_plan_id=plan.pk,
                    venue="otc",
                    type="buy",
                    trade_date=str(day),
                    amount=500,
                )
                if automatic:
                    self.assertEqual(generate(self.user.pk, plan.pk, day), "created")
                else:
                    result = self.client.post(
                        reverse("transactions:list"), payload, content_type="application/json"
                    )
                    self.assertEqual(result.status_code, 201, result.content)
                actual = plan.transactions.get(source="sip")
                self.assertEqual(actual.installment_slot.plan, plan)
                self.assertEqual(generate(self.user.pk, plan.pk, day), "skipped")
                duplicate = self.client.post(
                    reverse("transactions:list"), payload, content_type="application/json"
                )
                self.assertEqual(duplicate.status_code, 409)
                self.assertEqual(duplicate.json()["transaction_id"], str(actual.pk))

    def test_only_matching_debit_resolves_missing_rate_and_occupies_plan(self) -> None:
        """备汇、进度和执行日必须按同一计划的真实渠道、资产和实扣来源核对。"""
        self.asset.currency = "USD"
        self.asset.save()
        plan = self.plan(end_type="by_count", end_count=1)
        day = plan.start_date
        plan.fx_skips.create(scheduled=day, execution=day, amount=plan.amount)
        today = day + timedelta(days=1)
        self.order(plan, day, "pending", source="manual")
        self.assertEqual(usd_rate_dates(self.user, today), {day, today})
        self.order(
            plan, day, "pending", channel=UserChannel.objects.create(user=self.user, name="其他")
        )
        self.order(plan, day, "pending", asset=Asset.objects.create(code="OTHER", name="其他产品"))
        row = self.rows(str(day))[0]
        self.assertEqual(row["pending_count"], 0)
        self.assertFalse(quota_full(plan))
        self.assertEqual(usd_rate_dates(self.user, today), {day, today})
        self.order(plan, day, "pending")
        self.assertEqual(usd_rate_dates(self.user, today), {today})
        self.assertTrue(quota_full(plan))
        self.assertEqual(self.rows(str(day))[0]["pending_count"], 1)

    def test_partial_and_full_over_target_and_failed_voided_deduplication(self) -> None:
        """全额和部分确认均计含费确认原币；失败及作废释放名额但不在原日重扣。"""
        self.asset.currency = "USD"
        self.asset.save()
        plan = self.plan(end_type="by_count", end_count=3)
        self.order(plan, date(2026, 11, 16), "confirmed", confirmed_amount=300, fee=5, fx_rate=7)
        self.order(plan, date(2026, 11, 23), "confirmed", amount=250, fx_rate=7)
        last = self.order(plan, date(2026, 11, 30), "pending")
        self.order(plan, date(2026, 11, 12), "confirmed", source="manual")
        row = self.rows("2026-11-30")[0]
        self.assertEqual(
            (row["confirmed_count"], row["pending_count"], row["next_deduction_date"]), (2, 1, None)
        )
        self.assertEqual(
            (row["currency"], row["total_invested"], row["amount"], row["status"]),
            ("USD", "550.00", "500.00", "active"),
        )
        for state in ["voided", "failed"]:
            Transaction.objects.filter(pk=last.pk).update(
                status=state,
                confirmed_amount=0 if state == "failed" else None,
                failed_on=last.trade_date if state == "failed" else None,
            )
            row = self.rows("2026-11-30")[0]
            self.assertEqual((row["pending_count"], row["next_deduction_date"]), (0, "2026-12-07"))
        self.order(plan, date(2026, 12, 7), "confirmed")
        self.order(plan, date(2026, 12, 14), "confirmed")
        row = self.rows("2026-12-14")[0]
        self.assertEqual(
            (row["confirmed_count"], row["total_invested"], row["next_deduction_date"]),
            (4, "1550.00", None),
        )

    def test_due_uses_effective_date_historical_notices_and_joint_openings(self) -> None:
        """美股感恩节休市，旧申请沿用原公告；未知 T 不因实扣已久而报逾期。"""
        self.asset.type, self.asset.market = "qdii", "US"
        self.asset.save()
        plan = self.plan(status="paused")
        t = date(2026, 11, 24)
        self.assertEqual(expected_confirm_date(self.asset, t), date(2026, 11, 27))
        AssetRule.objects.create(
            asset=self.asset,
            effective_from=t,
            announcement="T+1",
            confirmation_days=1,
            open_calendar="CN_US",
        )
        AssetRule.objects.create(
            asset=self.asset,
            effective_from=date(2026, 11, 27),
            announcement="T+0",
            confirmation_days=0,
        )
        self.order(plan, date(2026, 11, 20), "pending")
        self.order(plan, date(2026, 11, 23), "pending", effective_application_date=t)
        self.order(plan, t, "pending", effective_application_date=date(2026, 11, 25))
        self.order(
            plan, date(2026, 11, 27), "pending", effective_application_date=date(2026, 11, 27)
        )
        self.assertEqual(self.rows("2026-11-25")[0]["due_unconfirmed"], 0)
        self.assertEqual(self.rows("2026-11-27")[0]["due_unconfirmed"], 1)
        self.assertEqual(self.rows("2026-11-28")[0]["due_unconfirmed"], 3)

    def test_close_entire_week_and_skip_original_period(self) -> None:
        """春节整周休市，上期顺延不可挤占本周一，本周原笔生成后推下周。"""
        plan = self.plan(start_date=date(2024, 2, 5))
        day = date(2024, 2, 19)
        row = self.rows(day.isoformat())[0]
        self.assertEqual(
            (row["last_skip_reason"], row["last_skip_scheduled_date"]),
            ("postpone_exceeded", "2024-02-12"),
        )
        self.assertEqual(row["next_deduction_date"], "2024-02-19")
        self.assertTrue(row["show_last_skip"])
        self.order(plan, day, "pending")
        row = self.rows(day.isoformat())[0]
        self.assertEqual(
            (row["last_skip_scheduled_date"], row["next_deduction_date"]),
            ("2024-02-12", "2024-02-26"),
        )
        self.assertTrue(row["show_last_skip"])
        self.assertIsNone(row["current_postponement"])
        after = self.rows("2024-02-26")[0]
        self.assertFalse(after["show_last_skip"])
        self.assertEqual(after["last_skip_scheduled_date"], "2024-02-12")

    def test_skip_overseas_holiday_daily_weekend_and_resume(self) -> None:
        """感恩节仅美国休市，固定日期跳过，daily 取下次共同开市日。"""
        self.asset.market = "US"
        self.asset.save()
        fixed = self.plan(deduction_day=4, on_non_trading="skip")
        daily = self.plan(frequency="daily")
        weekend = self.plan(deduction_day=7, on_non_trading="skip")
        rows = {r["id"]: r for r in self.rows("2026-11-26")}
        self.assertEqual(
            (rows[fixed.pk]["last_skip_reason"], rows[fixed.pk]["next_deduction_date"]),
            ("overseas_holiday", "2026-12-03"),
        )
        self.assertEqual(rows[fixed.pk]["last_skip_scheduled_date"], "2026-11-26")
        self.assertTrue(rows[fixed.pk]["show_last_skip"])
        self.assertFalse(rows[daily.pk]["show_last_skip"])
        self.assertEqual(
            (rows[daily.pk]["last_skip_reason"], rows[daily.pk]["next_deduction_date"]),
            (None, "2026-11-27"),
        )
        self.assertEqual(
            (rows[weekend.pk]["last_skip_reason"], rows[weekend.pk]["next_deduction_date"]),
            ("domestic_holiday", None),
        )
        daily.last_resumed_on = date(2026, 11, 27)
        daily.save()
        rows = {r["id"]: r for r in self.rows("2026-11-27")}
        self.assertEqual(rows[daily.pk]["next_deduction_date"], "2026-11-30")
        later = {r["id"]: r for r in self.rows("2026-12-03")}
        self.assertFalse(later[fixed.pk]["show_last_skip"])

    def test_latest_skip_tracks_holidays_missing_rates_and_recovered_debits(self) -> None:
        """休市和缺汇取最近的原期，补扣后重新展示仍未解决的上次跳过。"""
        self.asset.market = "US"
        self.asset.currency = "USD"
        self.asset.save()
        plan = self.plan(deduction_day=4, on_non_trading="skip")
        previous = date(2026, 11, 19)
        today = date(2026, 12, 3)
        plan.fx_skips.create(scheduled=previous, execution=previous, amount=plan.amount)
        holiday = self.rows("2026-11-26")[0]
        self.assertEqual(holiday["last_skip_reason"], "overseas_holiday")
        self.assertEqual(holiday["next_deduction_date"], str(today))

        plan.fx_skips.create(scheduled=today, execution=today, amount=plan.amount)
        missed = self.rows(str(today))[0]
        self.assertEqual(missed["last_skip_reason"], "fx_unavailable")
        self.assertEqual(missed["last_skip_scheduled_date"], str(today))
        self.assertEqual(missed["next_deduction_date"], "2026-12-10")

        self.order(plan, today, "pending")
        recovered = self.rows(str(today))[0]
        self.assertEqual(recovered["last_skip_reason"], "overseas_holiday")
        self.assertEqual(recovered["last_skip_scheduled_date"], "2026-11-26")
        self.assertEqual(recovered["next_deduction_date"], "2026-12-10")

    def test_resume_preserves_biweekly_anchor_excludes_pending_postponement(self) -> None:
        """起始周的扣款日早于起始日则等到隔周。恢复当天和之前的原期均排除。"""
        biweekly = self.plan(frequency="biweekly", start_date=date(2026, 11, 18))
        weekly = self.plan(deduction_day=7, start_date=date(2026, 11, 22))
        rows = {r["id"]: r for r in self.rows("2026-11-22")}
        self.assertEqual(rows[biweekly.pk]["next_deduction_date"], "2026-11-30")
        self.assertEqual(rows[weekly.pk]["next_deduction_date"], "2026-11-23")
        weekly.last_resumed_on = date(2026, 11, 22)
        weekly.save()
        biweekly.last_resumed_on = date(2026, 11, 30)
        biweekly.save()
        rows = {r["id"]: r for r in self.rows("2026-11-23")}
        self.assertEqual(rows[weekly.pk]["next_deduction_date"], "2026-11-30")
        self.assertEqual(rows[biweekly.pk]["next_deduction_date"], "2026-12-14")

    def test_monthly_actual_cutoff_inclusive_and_anchor_preserved(self) -> None:
        """每月 12 日在周六休市，顺延到 14 日；截止日包含当天。"""
        plan = self.plan(
            frequency="monthly", deduction_day=12, end_type="by_date", end_date=date(2026, 12, 14)
        )
        self.assertEqual(self.rows("2026-12-13")[0]["next_deduction_date"], "2026-12-14")
        plan.end_date = date(2026, 12, 13)
        plan.save()
        self.assertIsNone(self.rows("2026-12-13")[0]["next_deduction_date"])
        plan.end_type = "unlimited"
        plan.save()
        self.order(plan, date(2026, 12, 14), "pending")
        self.assertEqual(self.rows("2026-12-14")[0]["next_deduction_date"], "2027-01-12")

    def test_current_postponement_survives_booking_until_next_original_day(self) -> None:
        """已实扣的顺延期和未来排期独立；名额占满和跨月都保留原期归属。"""
        monthly = self.plan(frequency="monthly", deduction_day=12)
        weekly = self.plan(deduction_day=6)
        limited = self.plan(deduction_day=6, end_type="by_count", end_count=1)
        monday = self.plan()
        missed = self.plan(deduction_day=6)
        voided = self.plan(deduction_day=6)
        wrong_day = self.plan(deduction_day=6)
        expected = {"scheduled": "2026-12-12", "execution": "2026-12-14"}
        before = {r["id"]: r for r in self.rows("2026-12-13")}
        self.assertEqual(before[weekly.pk]["current_postponement"], expected)
        self.assertIsNone(before[monday.pk]["current_postponement"])
        for plan in (monthly, weekly, limited, monday):
            self.order(plan, date(2026, 12, 14), "pending")
        self.order(voided, date(2026, 12, 14), "voided")
        self.order(wrong_day, date(2026, 12, 15), "pending")
        for day in ("2026-12-14", "2026-12-15"):
            rows = {r["id"]: r for r in self.rows(day)}
            for plan, next_date in [
                (monthly, "2027-01-12"),
                (weekly, "2026-12-21"),
                (limited, None),
            ]:
                self.assertEqual(
                    (rows[plan.pk]["current_postponement"], rows[plan.pk]["next_deduction_date"]),
                    (expected, next_date),
                )
            self.assertIsNone(rows[monday.pk]["current_postponement"])
            self.assertIsNone(rows[voided.pk]["current_postponement"])
        self.assertIsNone(rows[missed.pk]["current_postponement"])
        self.assertIsNone(rows[wrong_day.pk]["current_postponement"])
        following = {r["id"]: r for r in self.rows("2026-12-19")}
        self.assertEqual(
            following[weekly.pk]["current_postponement"],
            {"scheduled": "2026-12-19", "execution": "2026-12-21"},
        )
        self.assertIsNone(following[limited.pk]["current_postponement"])
        january = {r["id"]: r for r in self.rows("2027-01-12")}
        self.assertIsNone(january[monthly.pk]["current_postponement"])

    def test_blocked_products_and_last_representable_date(self) -> None:
        """资产暂停申购或已清盘时保留实扣进度；无法表示的下一期不影响全页。"""
        plan = self.plan(end_type="by_count", end_count=2)
        self.order(plan, date(2026, 11, 16), "confirmed", confirmed_amount=300)
        for state in ["suspended", "liquidated"]:
            Asset.objects.filter(pk=self.asset.pk).update(status=state)
            row = self.rows("2026-11-30")[0]
            self.assertEqual(
                (row["status"], row["next_deduction_date"], row["total_invested"]),
                ("active", None, "300.00"),
            )
            self.assertEqual(row["confirmed_count"], 1)
        Asset.objects.filter(pk=self.asset.pk).update(status="normal")
        terminal = self.plan(start_date=date.max, deduction_day=6)
        rows = {r["id"]: r for r in self.rows("2026-11-30")}
        self.assertIsNone(rows[terminal.pk]["next_deduction_date"])
        self.assertEqual(rows[plan.pk]["next_deduction_date"], "2026-11-30")

    def test_last_skip_checks_quota_on_the_scheduled_date(self) -> None:
        """满额期间不存在休市漏期；之后的作废或恢复不改写历史可用名额。"""
        self.asset.market = "US"
        self.asset.save()
        plan = self.plan(deduction_day=4, on_non_trading="skip", end_type="by_count", end_count=1)
        original = self.order(plan, date(2026, 11, 19), "pending")
        self.assertIsNone(self.rows("2026-11-27")[0]["last_skip_reason"])
        original.status = "voided"
        original.save()
        void = TransactionStatusChange.objects.create(
            transaction=original, previous_status="pending", new_status="voided"
        )
        TransactionStatusChange.objects.filter(pk=void.pk).update(
            occurred_at=datetime(2026, 11, 27, 8, tzinfo=UTC)
        )
        row = self.rows("2026-11-28")[0]
        self.assertEqual(
            (row["next_deduction_date"], row["last_skip_reason"]), ("2026-12-03", None)
        )
        TransactionStatusChange.objects.filter(pk=void.pk).update(
            occurred_at=datetime(2026, 11, 25, 8, tzinfo=UTC)
        )
        original.status = "pending"
        original.save()
        restore = TransactionStatusChange.objects.create(
            transaction=original, previous_status="voided", new_status="pending"
        )
        TransactionStatusChange.objects.filter(pk=restore.pk).update(
            occurred_at=datetime(2026, 11, 27, 8, tzinfo=UTC)
        )
        row = self.rows("2026-11-28")[0]
        self.assertEqual(
            (row["next_deduction_date"], row["last_skip_scheduled_date"]), (None, "2026-11-26")
        )

    def test_only_eligible_periods_under_known_plan_terms_can_be_reported(self) -> None:
        """仅改金额不影响历史；暂停和改排期不能凭当前规则重写已有的节假日归因。"""
        self.asset.market = "US"
        self.asset.save()
        plan = self.plan(deduction_day=4, on_non_trading="skip")
        plan.amount = 400
        plan.save()
        self.assertEqual(self.rows("2026-11-27")[0]["last_skip_scheduled_date"], "2026-11-26")
        plan.status = "paused"
        plan.save()
        plan.amount = 300
        plan.save()
        plan.past_schedules.update(ended_at=datetime(2026, 12, 12, 8, tzinfo=UTC))
        self.assertEqual(self.rows("2026-11-27")[0]["last_skip_scheduled_date"], "2026-11-26")
        edited = self.plan(deduction_day=5, on_non_trading="skip")
        self.assertIsNone(self.rows("2026-11-30")[0]["last_skip_reason"])
        SIPPlan.objects.filter(pk=edited.pk).update(deduction_day=4)
        edited.refresh_from_db()
        self.assertIsNotNone(edited.schedule_known_since)
        edited.amount = 200
        edited.save()
        self.assertIsNone(self.rows("2026-11-30")[0]["last_skip_reason"])

    def test_restored_order_occupies_one_slot(self) -> None:
        """扣款作废后恢复，原期次只占一个名额。"""
        self.asset.market = "US"
        self.asset.save()
        plan = self.plan(deduction_day=4, on_non_trading="skip", end_type="by_count", end_count=2)
        old = self.order(plan, date(2026, 11, 19), "pending")
        void = TransactionStatusChange.objects.create(
            transaction=old, previous_status="pending", new_status="voided"
        )
        TransactionStatusChange.objects.filter(pk=void.pk).update(
            occurred_at=datetime(2026, 11, 20, 8, tzinfo=UTC)
        )
        restore = TransactionStatusChange.objects.create(
            transaction=old, previous_status="voided", new_status="pending"
        )
        TransactionStatusChange.objects.filter(pk=restore.pk).update(
            occurred_at=datetime(2026, 11, 24, 8, tzinfo=UTC)
        )
        row = self.rows("2026-11-27")[0]
        self.assertEqual((row["pending_count"], row["last_skip_scheduled_date"]), (1, "2026-11-26"))

    def test_failed_history_is_fetched_in_bulk(self) -> None:
        """同一列表从一笔失败增长到二十笔，消费失败日和名额历史的 SQL 数量恒定。"""
        plan = self.plan(end_type="by_count", end_count=1)
        first = date(2026, 10, 1)
        self.order(plan, first, "failed", confirmed_amount=0, failed_on=first)
        with CaptureQueriesContext(connection) as single:
            self.rows("2026-11-27")
        for offset in range(1, 20):
            day = first + timedelta(days=offset)
            self.order(plan, day, "failed", confirmed_amount=0, failed_on=day)
        with self.assertNumQueries(len(single)):
            self.rows("2026-11-27")

    def test_closed_product_and_ended_plan_preserve_prior_eligible_skips(self) -> None:
        """产品或计划停扣以前可证的跳过保留，暂停中的计划不会产生新记录。"""
        self.asset.market = "US"
        self.asset.save()
        stopped = self.plan(deduction_day=4, on_non_trading="skip")
        ended = self.plan(deduction_day=4, on_non_trading="skip")
        always_paused = self.plan(status="paused", deduction_day=4, on_non_trading="skip")
        SIPPlan.objects.filter(pk=ended.pk).update(status="ended")
        Asset.objects.filter(pk=self.asset.pk).update(status="suspended")
        for plan in (stopped, ended):
            plan.past_schedules.update(ended_at=datetime(2026, 12, 12, 8, tzinfo=UTC))
        rows = {r["id"]: r for r in self.rows("2026-12-12")}
        for plan in (stopped, ended):
            row = rows[plan.pk]
            self.assertEqual(
                (
                    row["last_skip_reason"],
                    row["last_skip_scheduled_date"],
                    row["next_deduction_date"],
                ),
                ("overseas_holiday", "2026-11-26", None),
            )
        self.assertIsNone(rows[always_paused.pk]["last_skip_reason"])

    def test_no_postponement_from_period_with_full_quota(self) -> None:
        """周日原期无名额，周一作废旧扣款只允许下一期生成。"""
        plan = self.plan(deduction_day=7, end_type="by_count", end_count=1)
        old = self.order(plan, date(2026, 12, 7), "voided")
        release = TransactionStatusChange.objects.create(
            transaction=old, previous_status="pending", new_status="voided"
        )
        TransactionStatusChange.objects.filter(pk=release.pk).update(
            occurred_at=datetime(2026, 12, 14, 2, tzinfo=UTC)
        )
        self.assertEqual(self.rows("2026-12-14")[0]["next_deduction_date"], "2026-12-21")

    def test_last_real_date_orders_before_null(self) -> None:
        """无未来日期的计划即使 ID 更小，排序也在可执行的最后一天之后。"""
        no_date = self.plan(start_date=date.max, deduction_day=6)
        last_day = self.plan(start_date=date.max, deduction_day=date.max.isoweekday())
        rows = self.rows("2026-12-12")
        self.assertEqual(
            [(r["id"], r["next_deduction_date"]) for r in rows],
            [(last_day.pk, "9999-12-31"), (no_date.pk, None)],
        )

    def test_old_count_limit_applies_to_history_after_switch_to_unlimited(self) -> None:
        """切换为不限期数后，旧版本仍按各原定日的实际可用名额解释休市。"""
        self.asset.market = "US"
        self.asset.save()
        full = self.plan(deduction_day=4, on_non_trading="skip", end_type="by_count", end_count=1)
        free = self.plan(deduction_day=4, on_non_trading="skip", end_type="by_count", end_count=2)
        for plan in (full, free):
            self.order(plan, date(2026, 11, 19), "pending")
        SIPPlan.objects.update(end_type="unlimited", end_count=None)
        with patch("sips.domain.schedule.timezone.localdate", return_value=date(2026, 12, 12)):
            rows = {r["id"]: r for r in self.rows("2026-12-12")}
        self.assertIsNone(rows[full.pk]["last_skip_reason"])
        self.assertEqual(rows[free.pk]["last_skip_scheduled_date"], "2026-11-26")

    def test_count_changes_keep_only_previously_eligible_postponements(self) -> None:
        """顺延日改目标：原有名额且当前仍有名额才可执行，周期修改则重新排期。"""
        self.asset.market = "US"
        self.asset.save()
        eligible = self.plan(deduction_day=4, end_type="by_count", end_count=2)
        full = self.plan(deduction_day=4, end_type="by_count", end_count=1)
        shrunk = self.plan(deduction_day=4, end_type="by_count", end_count=2)
        reanchored = self.plan(deduction_day=3, end_type="unlimited")
        for plan in (eligible, full, shrunk):
            self.order(plan, date(2026, 11, 19), "pending")
        SIPPlan.objects.filter(pk__in=[eligible.pk, full.pk]).update(end_count=3)
        SIPPlan.objects.filter(pk=shrunk.pk).update(end_count=1)
        SIPPlan.objects.filter(pk=reanchored.pk).update(deduction_day=4)
        with patch("sips.domain.schedule.timezone.localdate", return_value=date(2026, 11, 27)):
            rows = {r["id"]: r for r in self.rows("2026-11-27")}
        self.assertEqual(rows[eligible.pk]["next_deduction_date"], "2026-11-27")
        self.assertEqual(rows[full.pk]["next_deduction_date"], "2026-12-03")
        self.assertIsNone(rows[shrunk.pk]["next_deduction_date"])
        self.assertEqual(rows[reanchored.pk]["next_deduction_date"], "2026-12-03")

    def test_continuous_terms_share_eligible_skip_on_edit_day(self) -> None:
        """同一个休市日内连续调整目标和结束条件，所有版本均可执行时保留原期。"""
        day = date(2026, 12, 12)
        plan = self.plan(
            start_date=date(2026, 12, 6),
            frequency="monthly",
            deduction_day=12,
            on_non_trading="skip",
            end_type="by_count",
            end_count=2,
        )
        before = self.rows(day.isoformat())[0]
        self.assertEqual(
            (before["last_skip_scheduled_date"], before["last_skip_reason"]),
            ("2026-12-12", "domestic_holiday"),
        )
        SIPPlan.objects.filter(pk=plan.pk).update(end_count=3)
        SIPPlan.objects.filter(pk=plan.pk).update(end_type="by_date", end_date=day)
        with patch("sips.domain.schedule.timezone.localdate", return_value=day):
            for viewing in [day, day + timedelta(days=1)]:
                after = self.rows(viewing.isoformat())[0]
                self.assertEqual(
                    (after["last_skip_scheduled_date"], after["last_skip_reason"]),
                    ("2026-12-12", "domestic_holiday"),
                )

    def test_edit_day_skip_requires_eligibility_across_every_version(self) -> None:
        """原版或中间版满额、改周期或停扣时，当天不臆造可执行的休市期次。"""
        stamp = date(2026, 12, 12)
        args = dict(
            start_date=date(2026, 12, 6),
            frequency="weekly",
            deduction_day=6,
            on_non_trading="skip",
            end_type="by_count",
            end_count=2,
        )
        old_full = self.plan(**(args | {"end_count": 1}))
        once_full = self.plan(**args)
        prior_friday = self.plan(**(args | {"deduction_day": 5}))
        paused = self.plan(**args)
        for plan in (old_full, once_full):
            self.order(plan, date(2026, 12, 7), "pending")
        SIPPlan.objects.filter(pk=old_full.pk).update(end_count=3)
        SIPPlan.objects.filter(pk=once_full.pk).update(end_count=1)
        SIPPlan.objects.filter(pk=once_full.pk).update(end_count=3)
        SIPPlan.objects.filter(pk=prior_friday.pk).update(deduction_day=6)
        SIPPlan.objects.filter(pk=paused.pk).update(status="paused")
        with patch("sips.domain.schedule.timezone.localdate", return_value=stamp):
            for viewing in (stamp, stamp + timedelta(days=1)):
                rows = self.rows(viewing.isoformat())
                self.assertEqual(
                    [(r["last_skip_scheduled_date"], r["last_skip_reason"]) for r in rows],
                    [(None, None)] * 4,
                )

    def test_postponed_capacity_is_stable_from_scheduled_day_through_execution(self) -> None:
        """跨周末连续查询：原有名额才可顺延，原定日扩大目标不会追补满额期次。"""
        saturday = date(2026, 12, 12)
        fields = dict(
            start_date=date(2026, 11, 1),
            frequency="monthly",
            deduction_day=12,
            on_non_trading="postpone",
            end_type="by_count",
        )
        was_full = self.plan(**fields, end_count=1)
        had_room = self.plan(**fields, end_count=2)
        monday = self.plan(end_type="by_count", end_count=1)
        for plan in (was_full, had_room):
            self.order(plan, date(2026, 11, 12), "pending")
        SIPPlan.objects.filter(pk=was_full.pk).update(end_count=2)
        SIPPlan.objects.filter(pk=had_room.pk).update(end_count=3)
        with patch("sips.domain.schedule.timezone.localdate", return_value=saturday):
            for days_later in range(3):
                rows = {
                    r["id"]: r
                    for r in self.rows((saturday + timedelta(days=days_later)).isoformat())
                }
                self.assertEqual(rows[was_full.pk]["next_deduction_date"], "2027-01-12")
                self.assertEqual(rows[had_room.pk]["next_deduction_date"], "2026-12-14")
                self.assertEqual(rows[had_room.pk]["next_scheduled_date"], "2026-12-12")
                self.assertEqual(rows[monday.pk]["next_deduction_date"], "2026-12-14")
                self.assertEqual(rows[monday.pk]["next_scheduled_date"], "2026-12-14")
