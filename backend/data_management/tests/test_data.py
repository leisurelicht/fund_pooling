"""使用独立账本验证预览、事务清空和共享行情。"""

from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
from threading import Event
from typing import Any
from unittest.mock import patch
from uuid import uuid4

from django.contrib.auth.models import User
from django.db import DatabaseError, connection, connections, models
from django.test import TransactionTestCase
from django.urls import reverse
from django.utils import timezone
from rest_framework.test import APIClient

from accounts.locks import locked_book
from channels.models import UserChannel
from core.tests.clients import open_page
from market_data.models import AssetPrice, FxRate
from portfolio.domain.position import calculate_positions
from preferences.models import UserPreferences
from quote_sync.models import QuoteSyncState
from quote_sync.services import sync_quotes
from sips.models import (
    SIPCreateRequest,
    SIPMissingRate,
    SIPPlan,
    SIPReconciliation,
    SIPScheduleWindow,
    SIPSlotOccupancy,
)
from snapshots.models import (
    DailySnapshot,
    SnapshotFxDependency,
    SnapshotPriceDependency,
    SnapshotQuoteUse,
    SnapshotRebuild,
)
from snapshots.settlement import settle_day
from transactions.models import RedemptionCancellation, Transaction, TransactionStatusChange
from transactions.tests.confirmation_book import ConfirmationBook


class DataTests(ConfirmationBook, TransactionTestCase):
    """验证实际提交、回滚和两条连接上的写入排序。"""

    def setUp(self) -> None:
        """创建一笔初始持仓和独立测试用户。"""
        self.seed()
        self.stats = reverse("data_management:stats")
        self.clear = reverse("data_management:clear")
        self.confirm = {"confirm_text": "确认删除", "user_id": self.user.pk}
        self.other = User.objects.create_user("peer", email="peer@example.test")

    def preview(self) -> dict[str, int]:
        """读取本账号预览。"""
        response = self.client.get(self.stats)
        self.assertEqual(response.status_code, 200)
        return response.json()

    def test_exact_confirmation_and_identity_required(self) -> None:
        """空白、错字、额外字段及预览后切换账号都不能触发删除。"""
        self.assertEqual(self.stats, "/api/data-management/stats/")
        self.assertEqual(self.clear, "/api/data-management/clear/")
        before = self.preview()
        self.assertEqual(before["sync_states"], 0)
        self.assertEqual(before["transactions"], 1)
        self.assertFalse(QuoteSyncState.objects.exists())
        invalid: tuple[object, ...] = (
            {},
            [],
            {"confirm_text": "确认删除"},
            self.confirm | {"confirm_text": "删除"},
            self.confirm | {"confirm_text": "确认删除\n"},
            self.confirm | {"confirm_text": " 确认删除"},
            self.confirm | {"confirm_text": None},
            self.confirm | {"user_id": str(self.user.pk)},
            self.confirm | {"user": self.other.pk},
            self.confirm | {"user_id": self.other.pk},
        )
        for payload in invalid:
            with self.subTest(payload=payload):
                response = self.client.post(self.clear, payload, content_type="application/json")
                self.assertEqual(response.status_code, 400)
        self.assertEqual(self.preview(), before)
        self.assertEqual(self.client.get(self.clear).status_code, 405)
        self.client.logout()
        self.assertEqual(self.client.get(self.stats).status_code, 403)
        self.assertEqual(self.client.post(self.clear, self.confirm).status_code, 403)
        self.assertTrue(Transaction.objects.filter(user=self.user).exists())

    def test_stale_session_cannot_preview_or_clear(self) -> None:
        """另一标签页已切换账号时，过期页面不能预览或清空当前账本。"""
        headers = {"X-User-Id": str(self.other.pk)}
        before = self.preview()
        self.assertEqual(self.client.get(self.stats, headers=headers).status_code, 403)
        response = self.client.post(
            self.clear, self.confirm, content_type="application/json", headers=headers
        )
        self.assertEqual(response.status_code, 403)
        self.assertEqual(self.preview(), before)
        self.assertIn("no-store", self.client.get(self.stats).headers["Cache-Control"])
        self.assertEqual(self.client.get("/api/portfolio/data/stats/").status_code, 404)
        self.assertEqual(
            self.client.post("/api/portfolio/data/clear/", self.confirm).status_code, 404
        )
        self.assertEqual(self.preview(), before)

    def test_non_sip_void_counted_as_ledger_history(self) -> None:
        """普通交易撤销属于账本。清空预览、交易详情和删除回执应指向同一条历史。"""
        order = Transaction.objects.get(user=self.user)
        self.assertIsNone(order.sip_plan_id)
        void = reverse("transactions:void", args=[order.pk])
        response = self.client.post(void, {}, content_type="application/json")
        self.assertEqual(response.status_code, 200)
        history = order.status_changes.get()
        detail = self.client.get(reverse("transactions:detail", args=[order.pk])).json()
        self.assertEqual(detail["status_changes"][0]["id"], history.pk)
        counts = self.preview()
        self.assertEqual(counts["transaction_status_changes"], 1)
        self.assertEqual(counts["sip_plans"], 0)
        self.assertEqual(counts["sip_reconciliations"], 0)
        result = self.client.post(self.clear, self.confirm, content_type="application/json")
        self.assertEqual(result.status_code, 200)
        self.assertEqual(result.json(), counts)
        self.assertFalse(TransactionStatusChange.objects.exists())

    def register_plan(self, channel: UserChannel, key: str) -> str:
        """先登记一份真实的定投创建请求。"""
        response = self.client.post(
            reverse("sips:create-requests"),
            {
                "asset_code": self.asset.code,
                "channel_id": channel.pk,
                "amount": "100.00",
                "frequency": "daily",
                "start_date": str(self.mon),
                "end_type": "unlimited",
            },
            headers={"Idempotency-Key": key},
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 201, response.content)
        return str(response.json()["id"])

    def seed_related_records(self) -> None:
        """同时持有回单、结案、补位核对、空期次、已扣期次及两种快照依赖。"""
        sale = self.order("sell", shares=80)
        self.assertEqual(self.post(sale, **self.partial(sale)).status_code, 200)
        self.assertEqual(SnapshotRebuild.objects.get(user=self.user).from_date, self.wed)
        RedemptionCancellation.objects.create(
            transaction=sale, cancelled_on=self.thu, released_shares=30, client_request_id=uuid4()
        )
        registered = self.register_plan(self.bank, str(uuid4()))
        confirmed = self.client.post(
            reverse("sips:plan-list"), {"request_id": registered}, content_type="application/json"
        )
        self.assertEqual(confirmed.status_code, 201, confirmed.content)
        plan = SIPPlan.objects.get(pk=confirmed.json()["id"])
        SIPScheduleWindow.objects.create(
            plan=plan,
            ended_at=timezone.now(),
            continues_cycle=True,
            market="CN",
            start_date=self.mon,
            frequency="daily",
            on_non_trading="postpone",
            end_type="unlimited",
        )
        SIPMissingRate.objects.create(
            plan=plan, scheduled=self.thu, execution=self.thu, amount=plan.amount
        )
        old = self.order("buy", amount=100, sip_plan=plan, source="sip", status="voided")
        new = self.order("buy", amount=100, sip_plan=plan, source="sip")
        change = TransactionStatusChange.objects.create(
            transaction=old, replacement=new, previous_status="pending", new_status="voided"
        )
        SIPReconciliation.objects.create(
            change=change,
            reviewed_replacement=new,
            decision="replacement",
            client_request_id=uuid4(),
        )
        current = SIPSlotOccupancy.objects.create(plan=plan, slot=uuid4(), transaction=new)
        SIPSlotOccupancy.objects.create(plan=plan, slot=uuid4(), successor=current.slot)
        QuoteSyncState.objects.create(user=self.user)
        snap = DailySnapshot.objects.create(
            user=self.user,
            date=self.fri,
            total_market_value=0,
            remaining_cost=0,
            holding_gain=0,
            realized_gain=0,
            in_transit=0,
            net_inflow=0,
        )
        SnapshotPriceDependency.objects.create(
            snapshot=snap, asset=self.asset, date=self.fri, kind="nav", scope="valuation"
        )
        SnapshotFxDependency.objects.create(
            snapshot=snap, base="USD", quote="CNY", date=self.fri, scope="valuation"
        )
        SnapshotQuoteUse.objects.create(
            snapshot=snap, asset=self.asset, kind="close", currency="CNY", date=self.fri
        )

    def test_actual_deleted_counts_include_cascades_and_late_writes(self) -> None:
        """预览与清空范围相同，清空后空账本可重复操作，不影响账号。"""
        self.seed_related_records()
        prefs = UserPreferences.objects.create(
            user=self.user, theme="dark", green_up=True, price_sync_enabled=False
        )
        before = self.preview()
        self.assertEqual(
            before,
            {
                "user_id": self.user.pk,
                "transactions": 4,
                "channels": 1,
                "sip_plans": 1,
                "sip_create_requests": 1,
                "sync_states": 1,
                "snapshots": 1,
                "snapshot_rebuilds": 1,
                "redemption_receipts": 1,
                "redemption_cancellations": 1,
                "transaction_status_changes": 1,
                "sip_reconciliations": 1,
                "sip_slot_occupancies": 2,
                "sip_schedule_windows": 1,
                "sip_missing_rates": 1,
                "snapshot_price_dependencies": 1,
                "snapshot_fx_dependencies": 1,
                "snapshot_quote_uses": 1,
            },
        )
        UserChannel.objects.create(user=self.user, name="新增", is_archived=True)
        body = self.confirm
        response = self.client.post(self.clear, body, content_type="application/json")
        self.assertEqual(response.json(), before | {"channels": 2})
        empty = dict.fromkeys(before, 0) | {"user_id": self.user.pk}
        self.assertEqual(self.preview(), empty)
        self.assertEqual(
            self.client.post(self.clear, body, content_type="application/json").json(), empty
        )
        self.assertTrue(User.objects.filter(pk=self.user.pk).exists())
        self.assertFalse(SIPReconciliation.objects.exists())
        self.assertFalse(SIPSlotOccupancy.objects.exists())
        prefs.refresh_from_db()
        self.assertEqual(
            (prefs.theme, prefs.green_up, prefs.price_sync_enabled), ("dark", True, False)
        )
        self.assertFalse(QuoteSyncState.objects.filter(user=self.user).exists())

    def test_clear_revokes_all_creation_requests(self) -> None:
        """清空后旧请求全部失效，复用登记键也不能让原确认编号恢复。"""
        open_page(self.client, self.other)
        peer = self.register_plan(
            UserChannel.objects.create(user=self.other, name="同行"), str(uuid4())
        )
        open_page(self.client, self.user)
        key = str(uuid4())
        pending = self.register_plan(self.bank, key)
        original = SIPCreateRequest.objects.get(pk=pending)
        completed = self.register_plan(self.bank, str(uuid4()))
        cancelled = self.register_plan(self.bank, str(uuid4()))
        expired = self.register_plan(self.bank, str(uuid4()))
        SIPCreateRequest.objects.filter(pk=expired).update(expires_at=timezone.now())
        url = reverse("sips:plan-list")
        self.assertEqual(self.client.post(url, {"request_id": completed}).status_code, 201)
        self.client.delete(reverse("sips:create-request", args=[cancelled]))
        self.assertEqual(self.preview()["sip_create_requests"], 4)
        result = self.client.post(self.clear, self.confirm, content_type="application/json")
        self.assertEqual(result.json()["sip_create_requests"], 4)
        self.assertEqual(str(SIPCreateRequest.objects.get().pk), peer)
        self.assertEqual(self.client.get(reverse("sips:create-requests")).json(), [])
        for pk in (pending, completed, cancelled, expired):
            self.assertEqual(
                self.client.get(reverse("sips:create-request", args=[pk])).status_code, 404
            )
            self.assertEqual(self.client.post(url, {"request_id": pk}).status_code, 404)
            self.assertEqual(
                self.client.delete(reverse("sips:create-request", args=[pk])).status_code, 404
            )
        late = self.client.post(
            reverse("sips:create-requests"),
            original.terms,
            headers={"Idempotency-Key": key},
            content_type="application/json",
        )
        self.assertEqual(late.status_code, 400)
        self.assertIn("channel_id", late.json())
        replacement = self.register_plan(
            UserChannel.objects.create(user=self.user, name="银行"), key
        )
        self.assertNotEqual(replacement, pending)
        self.assertEqual(self.client.post(url, {"request_id": pending}).status_code, 404)
        self.assertFalse(SIPPlan.objects.exists())

    def test_rollback_last_delete(self) -> None:
        """删除同步状态失败时，此前的交易、回单、计划、渠道和快照全部回滚。"""
        self.seed_related_records()
        before = self.preview()
        old_delete = models.QuerySet.delete

        def fail_last(qs: models.QuerySet[models.Model]) -> tuple[int, dict[str, int]]:
            if qs.model is QuoteSyncState:
                self.assertFalse(Transaction.objects.exists())
                self.assertFalse(SIPCreateRequest.objects.exists())
                self.assertFalse(SIPPlan.objects.exists())
                self.assertFalse(DailySnapshot.objects.exists())
                raise DatabaseError("数据库拒绝删除")
            return old_delete(qs)

        with patch.object(models.QuerySet, "delete", fail_last):
            result = self.client.post(self.clear, self.confirm, content_type="application/json")
        self.assertEqual(result.status_code, 503)
        self.assertEqual(self.preview(), before)

    def test_other_book_still_uses_manual_prices_and_rates(self) -> None:
        """另一账本的计划、快照和实时估值不变，共享的手工与自动数据按原键保留。"""
        self.asset.currency = "USD"
        self.asset.save(update_fields=["currency"])
        for day, source, price, rate in ((self.mon, "auto", 1, 7), (self.tue, "manual", 2, 8)):
            AssetPrice.objects.create(
                asset=self.asset, date=day, kind="nav", source=source, price=price
            )
            FxRate.objects.create(date=day, base="USD", quote="CNY", source=source, rate=rate)
        prices = list(AssetPrice.objects.values())
        rates = list(FxRate.objects.values())
        bank = UserChannel.objects.create(user=self.other, name="同行")
        self.order(
            "opening_balance",
            user=self.other,
            channel=bank,
            amount=100,
            shares=100,
            status="confirmed",
            fx_rate=7,
        )
        SIPPlan.objects.create(
            user=self.other,
            asset=self.asset,
            channel=bank,
            amount=100,
            frequency="daily",
            start_date=self.mon,
        )
        UserPreferences.objects.create(user=self.other, price_sync_enabled=False)
        QuoteSyncState.objects.create(user=self.other)
        settle_day(self.other, self.tue)
        snap = DailySnapshot.objects.get(user=self.other)
        self.assertEqual(snap.total_market_value, 1600)
        open_page(self.client, self.other)
        other_before = self.preview()
        open_page(self.client, self.user)
        self.assertEqual(
            self.client.post(
                f"{self.clear}?user={self.other.pk}", self.confirm, content_type="application/json"
            ).status_code,
            200,
        )
        self.assertFalse(Transaction.objects.filter(user=self.user).exists())
        self.assertEqual(list(AssetPrice.objects.values()), prices)
        self.assertEqual(list(FxRate.objects.values()), rates)
        open_page(self.client, self.other)
        self.assertEqual(self.preview(), other_before)
        snap.refresh_from_db()
        self.assertEqual(snap.total_market_value, 1600)
        _, totals = calculate_positions(self.other, self.tue, group="asset")
        self.assertEqual(totals.market_value, 1600)

    def test_clear_during_quote_request(self) -> None:
        """旧回执不会复活已删除的同步状态，也不会污染新账本和保留的偏好。"""
        preferences = UserPreferences.objects.create(user=self.user, price_sync_enabled=False)

        def clear_before_reply(*args: Any, **kwargs: Any) -> dict[object, Decimal]:
            reply = self.client.post(self.clear, self.confirm, content_type="application/json")
            self.assertEqual(reply.json()["sync_states"], 1)
            preferences.refresh_from_db()
            self.assertFalse(preferences.price_sync_enabled)
            preferences.fx_sync_enabled = False
            preferences.save(update_fields=["fx_sync_enabled"])
            QuoteSyncState.objects.create(user=self.user)
            return {self.fri: Decimal("7.1")}

        with patch(
            "market_data.providers.sources.usd_cny_rates", side_effect=clear_before_reply
        ) as fx:
            sync_quotes(self.user)
        fx.assert_called_once()
        preferences.refresh_from_db()
        self.assertFalse(preferences.fx_sync_enabled)
        state = QuoteSyncState.objects.get(user=self.user)
        self.assertIsNone(state.fx_synced_at)
        self.assertEqual(state.last_sync_failures, [])

    def test_wait_for_book_writer(self) -> None:
        """清空等待先持有用户行锁的记账请求完成，并包含该笔新交易。"""
        blocked = Event()

        def watch(execute: Callable[..., Any], sql: str, *args: Any) -> Any:
            if "FOR NO KEY UPDATE" in sql and "auth_user" in sql:
                blocked.set()
            return execute(sql, *args)

        def clear() -> dict[str, int]:
            try:
                client = APIClient()
                open_page(client, self.user)
                with connection.execute_wrapper(watch):
                    return client.post(self.clear, self.confirm, format="json").json()
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=1) as pool:
            with locked_book(self.user.pk):
                pending = pool.submit(clear)
                self.assertTrue(blocked.wait(10))
                self.order("buy", amount=50)
            self.assertEqual(pending.result(timeout=10)["transactions"], 2)
        self.assertFalse(Transaction.objects.filter(user=self.user).exists())
