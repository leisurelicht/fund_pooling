"""跨应用并发测试，使用不同 PostgreSQL 连接控制真实请求之间的提交顺序。"""

from collections.abc import Callable
from datetime import date, datetime, timedelta
from decimal import Decimal
from http import HTTPStatus
from time import monotonic
from typing import Any
from unittest.mock import patch

from django.contrib import admin
from django.contrib.admin.models import LogEntry
from django.contrib.auth.models import User
from django.db import connection, transaction
from django.test import Client, RequestFactory, TransactionTestCase, override_settings
from django.urls import reverse

from channels.models import UserChannel
from core.admin import STALE_EDIT
from core.tests.clients import open_page
from core.tests.concurrency import Gate
from data_management.services import clear_data
from market_data.calendar import SHANGHAI
from market_data.models import Asset, AssetPrice, FxRate
from market_data.providers import sources
from market_data.services.quotes import store_quotes
from preferences.models import UserPreferences
from quote_sync import services as quotes
from quote_sync.models import QuoteSyncState
from sips.models import SIPPlan, SIPSlotOccupancy
from sips.services.scheduler import generate
from snapshots.models import DailySnapshot, SnapshotPriceDependency, SnapshotRebuild
from snapshots.rebuilds import recalculate_range, run_rebuild
from snapshots.settlement import settle_day
from transactions.domain.ledger import load_ledger
from transactions.models import Transaction


@override_settings(SNAPSHOT_REBUILD_ON_COMMIT=False)
class BookConcurrencyCase(TransactionTestCase):
    """以真实提交、外键、触发器及多连接重现时序。行情在外部来源处模拟。"""

    mon = date(2026, 11, 16)
    tue = date(2026, 11, 17)
    wed = date(2026, 11, 18)

    def setUp(self) -> None:
        """准备新账本，固定业务日并禁止访问真实行情服务。"""
        now = datetime(2026, 11, 19, 10, tzinfo=SHANGHAI)
        start = monotonic()
        # 业务日固定，保留真实的时间推进以覆盖后台表单的并发修改检查。
        self.enterContext(
            patch(
                "django.utils.timezone.now",
                side_effect=lambda: now + timedelta(seconds=monotonic() - start),
            )
        )
        self.prices = self.enterContext(patch.object(sources, "fund_prices", return_value={}))
        self.rates = self.enterContext(patch.object(sources, "usd_cny_rates", return_value={}))
        self.u = User.objects.create_user("audit", email="audit@example.test")
        self.channel = UserChannel.objects.create(
            user=self.u, name="银行", type="bank", is_default=True
        )
        self.a = Asset.objects.create(code="AUDIT", name="测试", type="index")
        self.plan = SIPPlan.objects.create(
            user=self.u,
            channel=self.channel,
            asset=self.a,
            start_date=self.mon,
            frequency="daily",
            amount=100,
            end_type="by_count",
            end_count=1,
        )
        open_page(self.client, self.u)
        self.reader = Client()
        open_page(self.reader, self.u)
        self.staff = Client()
        self.operator = User.objects.create_superuser("operator", email="op@example.test")
        open_page(self.staff, self.operator)

    def buy(self) -> None:
        """准备持有十份的已确认交易。"""
        Transaction.objects.create(
            user=self.u,
            asset=self.a,
            channel=self.channel,
            trade_date=self.mon,
            confirm_date=self.mon,
            type="buy",
            venue="otc",
            status="confirmed",
            amount=100,
            confirmed_amount=100,
            shares=10,
            nav=10,
        )

    def replay(self) -> None:
        """调用实际的后台任务。"""
        run_rebuild(self.u.pk)

    def debit(self) -> str:
        """生成占用最后一个名额的自动扣款。"""
        return generate(self.u.pk, self.plan.pk, self.mon)

    def confirm(self) -> None:
        """通过真实交易接口确认扣款并完成重算。"""
        tx = Transaction.objects.get(sip_plan=self.plan)
        response = self.client.post(
            reverse("transactions:confirm", args=[tx.pk]),
            {"nav": "10", "shares": "10", "confirm_date": str(self.wed)},
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 200, response.content)
        self.replay()
        self.assertEqual(SIPPlan.objects.get(pk=self.plan.pk).status, "ended")

    def price(self, day: date, price: int) -> int:
        """保存成交所用基金的手工净值并运行同步修复。"""
        return store_quotes(
            prices=[AssetPrice(asset=self.a, kind="nav", date=day, price=price, source="manual")]
        )


class QuotePublicationTests(BookConcurrencyCase):
    """同步首次建行、下载期间的并发变化和结果发布。"""

    def gap(self) -> None:
        """保留已完成重算而待补行情的任务。"""
        self.buy()
        recalculate_range(self.u, self.mon, self.wed)
        self.assertTrue(SnapshotRebuild.objects.get(user=self.u).quote_request)

    def manual(self) -> Any:
        """手动同步与日结前同步使用相同的状态创建入口。"""
        return quotes.sync_quotes(self.u)

    def first_sync(self, peer: Callable[[], Any]) -> None:
        """在首次状态插入后、外键延期检查前切换到另一个事务。"""
        gate = Gate()

        def insert() -> None:
            with gate.sql('INSERT INTO "quote_sync_quotesyncstate"'):
                self.manual()

        gate.race(insert, peer)

    def test_first_sync_and_replay(self) -> None:
        """首次手动同步和后台补行情都应能提交。"""
        self.gap()
        self.first_sync(self.replay)
        self.assertEqual(QuoteSyncState.objects.count(), 1)
        self.assertFalse(SnapshotRebuild.objects.exists())

    def test_clear_during_first_sync(self) -> None:
        """清空应能覆盖已经插入、尚未提交的首次同步状态。"""
        self.first_sync(lambda: clear_data(self.u))
        self.assertFalse(QuoteSyncState.objects.exists(), "清空后出现了旧请求的状态行")

    def before_record(self, slow: Callable[[], Any], fast: Callable[[], Any]) -> Any:
        """在第一个请求即将发布结果时让另一个请求先完成。"""
        gate = Gate()
        record = quotes._record_sync

        def delayed(*args: Any, **kwargs: Any) -> None:
            if not gate.reached.is_set():
                gate.stop()
            record(*args, **kwargs)

        with patch.object(quotes, "_record_sync", delayed):
            result, _ = gate.race(slow, fast)
        return result

    def late_result(self, slow: Callable[[], Any], fast: Callable[[], Any]) -> None:
        """旧请求已下载完毕，另一条路径成功补齐相同的日期。"""
        self.gap()
        UserPreferences.objects.create(user=self.u, fx_sync_enabled=False)

        def finish() -> None:
            self.prices.return_value = {
                self.mon: Decimal(10),
                self.tue: Decimal(11),
                self.wed: Decimal(12),
            }
            fast()

        result = self.before_record(slow, finish)
        if result is not None:
            self.assertEqual(result["price"]["failures"], [])
        self.assertEqual(AssetPrice.objects.filter(asset=self.a).count(), 3)
        self.assertFalse(SnapshotPriceDependency.objects.exists())
        self.assertEqual(QuoteSyncState.objects.get(user=self.u).last_sync_failures, [])

    def test_late_manual_result(self) -> None:
        """手工同步的过期失败明细应被剔除。"""
        self.late_result(self.manual, self.replay)

    def test_late_replay_result(self) -> None:
        """后台同步的过期失败明细应被剔除。"""
        self.late_result(self.replay, self.manual)

    def test_late_fx_failure(self) -> None:
        """先返回的成功汇率不会被迟到的失败覆盖，慢请求的回执也须复核。"""

        def finish() -> None:
            self.rates.side_effect = lambda days: {day: Decimal("7.2") for day in days}
            self.assertEqual(self.manual()["fx"], {"success": 1, "failed": 0})

        result = self.before_record(self.manual, finish)
        self.assertEqual(result["fx"], {"success": 0, "failed": 0})
        self.assertEqual(FxRate.objects.get().rate, Decimal("7.2"))
        state = QuoteSyncState.objects.get(user=self.u)
        self.assertIsNotNone(state.fx_synced_at)
        self.assertFalse(state.last_sync_failures)

    def usd_debit(self) -> None:
        """按周一汇率扣款，周二确认，周三仍在等待新汇率。"""
        self.a.currency = "USD"
        self.a.save(update_fields=["currency"])
        store_quotes(
            rates=[
                FxRate(base="USD", quote="CNY", date=self.mon, rate=7),
                FxRate(base="USD", quote="CNY", date=self.tue, rate=Decimal("7.5")),
            ]
        )
        self.assertEqual(self.debit(), "created")
        self.confirm()

    def test_late_fx_fill_cannot_revise_a_completed_quote(self) -> None:
        """两次同步都看到缺口，较慢的补价不能再修改先落库且已完成结算的汇率。"""
        self.usd_debit()
        self.price(self.wed, 13)
        gate = Gate()

        def download(days: set[date]) -> dict[date, Decimal]:
            self.assertEqual(days, {self.wed})
            if not gate.reached.is_set():
                gate.stop()
                return {self.wed: Decimal("8.0")}
            return {self.wed: Decimal("8.5")}

        self.rates.side_effect = download
        late, first = gate.race(self.manual, self.manual)
        snap = self.u.snapshots.get(date=self.wed)
        self.assertEqual(snap.total_market_value, 1105)
        self.assertFalse(snap.fx_dependencies.exists())
        self.assertEqual(FxRate.objects.get(date=self.wed).rate, Decimal("8.5"))
        self.assertEqual(first["fx"], {"success": 1, "failed": 0})
        self.assertEqual(late["fx"], {"success": 0, "failed": 0})

    def test_replay_between_nav_and_fx(self) -> None:
        """净值已补、汇率还在下载时重算，不能丢失当日汇率依赖。"""
        self.usd_debit()
        self.prices.return_value = {self.wed: Decimal(13)}
        gate = Gate()

        def late_fx(days: set[date]) -> dict[date, Decimal]:
            self.assertFalse(connection.in_atomic_block)
            self.assertEqual(days, {self.wed})
            gate.stop()
            return {self.wed: Decimal("8.5")}

        def replay_with_previous_rate() -> None:
            recalculate_range(self.u, self.wed, self.wed)
            estimate = self.u.snapshots.get(date=self.wed)
            self.assertEqual((estimate.total_market_value, estimate.missing_fx), (975, 0))
            self.assertTrue(estimate.fx_dependencies.filter(date=self.wed).exists())

        self.rates.side_effect = late_fx
        gate.race(self.manual, replay_with_previous_rate)
        self.replay()
        snap = self.u.snapshots.get(date=self.wed)
        self.assertEqual((snap.total_market_value, snap.holding_gain), (1105, 405))
        self.assertFalse(snap.fx_dependencies.exists())
        self.assertEqual(self.plan.transactions.get().fx_rate, 7)
        self.assertFalse(SnapshotRebuild.objects.exists())

    def test_late_result_after_clear_and_recreate(self) -> None:
        """同一账号重新同步后，旧批次的成功时间和失败明细都不能串入新状态。"""
        self.buy()
        self.prices.return_value = {self.mon: Decimal(10)}

        def replace() -> None:
            self.assertEqual(clear_data(self.u)["sync_states"], 1)
            UserPreferences.objects.create(user=self.u, fx_sync_enabled=False)
            self.manual()

        self.before_record(self.manual, replace)
        state = QuoteSyncState.objects.get(user=self.u)
        self.assertEqual(state.revision, 1)
        self.assertIsNone(state.price_synced_at)
        self.assertFalse(state.last_sync_failures)
        self.assertFalse(Transaction.objects.exists())

    def test_slow_manual_sync_keeps_new_replay_failures(self) -> None:
        """同一时间戳下，慢请求仍须保留另一批次刚发现的缺价。"""
        instant = datetime(2026, 11, 19, 10, tzinfo=SHANGHAI)
        self.enterContext(patch("django.utils.timezone.now", return_value=instant))
        UserPreferences.objects.create(user=self.u, fx_sync_enabled=False)
        initial = QuoteSyncState.objects.create(user=self.u)
        self.assertEqual(initial.revision, 0)

        def new_gaps() -> None:
            self.gap()
            self.replay()
            published = QuoteSyncState.objects.get(user=self.u)
            self.assertEqual(published.updated_at, initial.updated_at)
            self.assertEqual(published.revision, 1)

        result = self.before_record(self.manual, new_gaps)
        self.assertEqual(result["price"]["failures"], [])
        current = QuoteSyncState.objects.get(user=self.u)
        self.assertEqual((current.updated_at, current.revision), (instant, 2))
        self.assertEqual(
            [row["date"] for row in current.last_sync_failures],
            list(map(str, (self.mon, self.tue, self.wed))),
        )

    def test_rolled_back_publication_keeps_its_revision_available(self) -> None:
        """同步结果与版本一起回滚，不产生一次虚假的并发发布。"""
        UserPreferences.objects.create(user=self.u, fx_sync_enabled=False)
        state = QuoteSyncState.objects.create(user=self.u)
        with transaction.atomic():
            self.manual()
            state.refresh_from_db()
            self.assertEqual(state.revision, 1)
            transaction.set_rollback(True)
        state.refresh_from_db()
        self.assertEqual(state.revision, 0)
        self.manual()
        state.refresh_from_db()
        self.assertEqual(state.revision, 1)
        self.assertIsNone(state.price_synced_at)
        self.assertIsNone(state.fx_synced_at)

    def test_repeat_failure_is_still_a_new_result(self) -> None:
        """下载期间另一批次重试得到完全相同的缺口，仍应保留该批次的结果。"""
        prefs = UserPreferences.objects.create(user=self.u, fx_sync_enabled=False)
        self.gap()
        self.replay()
        state = QuoteSyncState.objects.get(user=self.u)
        self.assertTrue(state.last_sync_failures)
        self.enterContext(patch("django.utils.timezone.now", return_value=state.updated_at))
        prefs.price_sync_enabled = False
        prefs.save()

        def retry() -> None:
            prefs.price_sync_enabled = True
            prefs.save()
            recalculate_range(self.u, self.mon, self.wed)
            self.replay()
            updated = QuoteSyncState.objects.get(user=self.u)
            self.assertEqual(updated.updated_at, state.updated_at)
            self.assertEqual(updated.revision, state.revision + 1)
            self.assertEqual(updated.last_sync_failures, state.last_sync_failures)

        self.before_record(self.manual, retry)
        current = QuoteSyncState.objects.get(user=self.u)
        self.assertEqual(current.revision, state.revision + 2)
        self.assertEqual(current.last_sync_failures, state.last_sync_failures)

    def test_replay_fallback_does_not_erase_an_independent_missing_price(self) -> None:
        """周三的备用报价可能也是周一的必需净值，只有补齐后才能清除周一的错误。"""
        UserPreferences.objects.create(user=self.u, fx_sync_enabled=False)
        self.gap()

        def retry_wednesday() -> None:
            quotes.sync_snapshot_quotes(self.u, (self.wed, self.wed))

        self.before_record(retry_wednesday, self.manual)
        state = QuoteSyncState.objects.get(user=self.u)
        self.assertEqual(state.revision, 2)
        self.assertCountEqual(
            [f["date"] for f in state.last_sync_failures],
            list(map(str, (self.mon, self.tue, self.wed))),
        )

        self.prices.side_effect = lambda asset, kind, days: (
            {self.mon: Decimal(10)} if self.mon in days else {}
        )
        retry_wednesday()
        state.refresh_from_db()
        self.assertEqual(state.revision, 3)
        self.assertTrue(AssetPrice.objects.filter(asset=self.a, date=self.mon).exists())
        self.assertCountEqual(
            [f["date"] for f in state.last_sync_failures], [str(self.tue), str(self.wed)]
        )

    def test_overlap_does_not_keep_a_previously_resolved_failure(self) -> None:
        """局部重试保留无关条目，全量同步仍须清理开始前就已解决的旧错误。"""
        UserPreferences.objects.create(user=self.u, fx_sync_enabled=False)
        self.gap()
        self.replay()
        self.price(self.mon, 10)

        def retry() -> None:
            recalculate_range(self.u, self.tue, self.wed)
            self.replay()

        self.before_record(self.manual, retry)
        failures = QuoteSyncState.objects.get(user=self.u).last_sync_failures
        self.assertEqual([f["date"] for f in failures], [str(self.tue), str(self.wed)])


class StaffWriteTests(BookConcurrencyCase):
    """后台修改与账本请求、定投调度及快照修复的交错提交。"""

    def staff_submission(
        self, obj: Any, changes: dict[str, str], *, actor: Client | None = None
    ) -> Callable[[], int]:
        """从实际后台页面取得表单与内联字段，避免直接调用模型保存。"""
        client = actor or self.staff
        meta = obj._meta
        url = reverse(f"admin:{meta.app_label}_{meta.model_name}_change", args=[obj.pk])
        page = client.get(url)
        self.assertEqual(page.status_code, 200)
        form = page.context["adminform"].form
        if "reviewed_version" in form.fields:
            self.assertContains(page, 'name="reviewed_version"')
        fields = {
            k: str(v) if v is not None else "" for k, v in form.initial.items() if k in form.fields
        }
        for key, field in form.fields.items():
            if field.__class__.__name__ == "BooleanField" and form.initial.get(key) is False:
                fields.pop(key, None)
        for inline in page.context["inline_admin_formsets"]:
            management = inline.formset.management_form
            fields.update({management.prefix + "-" + k: v for k, v in management.initial.items()})
        fields.update(changes)

        def post() -> int:
            result = client.post(url, {**fields, "_save": "Save"})
            self.assertIn(result.status_code, (200, 302, 403, 409))
            if result.status_code == HTTPStatus.OK:
                self.assertContains(result, STALE_EDIT)
            return result.status_code

        return post

    def old_form(self, obj: Any, changes: dict[str, str], other: Callable[[], Any]) -> None:
        """表单已验证，在后台执行 save_model 之前并发提交新值。"""
        handler = admin.site.get_model_admin(type(obj))
        request = RequestFactory().post("/")
        request.user = self.operator
        submit = self.staff_submission(obj, changes)
        if isinstance(obj, DailySnapshot):
            self.assertFalse(handler.has_add_permission(request))
            self.assertFalse(handler.has_change_permission(request, obj))
            self.assertFalse(handler.has_delete_permission(request, obj))
            self.assertNotIn("delete_selected", handler.get_actions(request))
            self.assertEqual(submit(), 403)
            other()
            # The admin redirects to the list when the row no longer exists.
            self.assertIn(submit(), (403, 302))
            return
        self.assertTrue(handler.has_change_permission(request, obj))
        original = handler.save_model
        gate = Gate()

        def save(*args: Any, **kwargs: Any) -> None:
            gate.stop()
            original(*args, **kwargs)

        with patch.object(handler, "save_model", save):
            status, _ = gate.race(submit, other)
        self.assertEqual(status, 409)

    def test_staff_note_cannot_undo_confirmation(self) -> None:
        """只修改备注不应改变交易状态或导致在途金额与快照分歧。"""
        self.assertEqual(self.debit(), "created")
        self.replay()
        tx = Transaction.objects.get(sip_plan=self.plan)
        self.old_form(tx, {"notes": "更正备注"}, self.confirm)
        tx.refresh_from_db()
        self.assertNotEqual(tx.notes, "更正备注")
        snap = DailySnapshot.objects.get(user=self.u, date=self.wed)
        self.assertEqual(
            (tx.status, load_ledger(self.u, self.wed).in_transit, snap.in_transit),
            ("confirmed", 0, 0),
        )

    def test_staff_amount_cannot_reopen_completed_plan(self) -> None:
        """调整计划金额不能撤销确认最后一期后自动结束的状态。"""
        self.assertEqual(self.debit(), "created")
        self.old_form(self.plan, {"amount": "200"}, self.confirm)
        self.plan.refresh_from_db()
        self.assertEqual((self.plan.status, self.plan.amount), ("ended", 100))

    def test_stale_page_before_submission(self) -> None:
        """页面打开后已确认扣款，即使后台 POST 尚未开始也要拒绝旧版本。"""
        self.assertEqual(self.debit(), "created")
        tx = self.plan.transactions.get()
        post = self.staff_submission(tx, {"notes": "原页面", "amount": "199"})
        self.confirm()
        self.assertEqual(post(), 200)
        tx.refresh_from_db()
        self.assertEqual((tx.status, tx.amount), ("confirmed", 100))
        self.assertNotEqual(tx.notes, "原页面")
        self.assertFalse(SnapshotRebuild.objects.exists())

    def test_ended_plan_and_debit_cannot_be_deleted(self) -> None:
        """后台可查看已结束计划，不能改状态或通过单删、批删拆散已确认的扣款。"""
        self.assertEqual(self.debit(), "created")
        self.confirm()
        tx = self.plan.transactions.get()
        plan_url = reverse("admin:sips_sipplan_change", args=[self.plan.pk])
        self.assertEqual(self.staff.get(plan_url).status_code, 200)
        with self.assertLogs("django.request", level="WARNING"):
            self.assertEqual(self.staff.post(plan_url, {"status": "active"}).status_code, 403)
            for name, pk in (("sips_sipplan", self.plan.pk), ("transactions_transaction", tx.pk)):
                url = reverse(f"admin:{name}_delete", args=[pk])
                self.assertEqual(self.staff.post(url, {"post": "yes"}).status_code, 403)
            bulk = reverse("admin:transactions_transaction_changelist")
            response = self.staff.post(
                bulk, {"action": "delete_selected", "_selected_action": [tx.pk], "post": "yes"}
            )
            self.assertEqual(response.status_code, 403)
        self.plan.refresh_from_db()
        self.assertEqual(self.plan.status, "ended")
        self.assertEqual(self.plan.transactions.get().status, "confirmed")

    def test_staff_correction_preserves_plan_and_slot(self) -> None:
        """条款只影响未来，实扣更正重算在途，单独改备注不重排任务。"""
        self.assertEqual(self.debit(), "created")
        self.replay()
        tx = self.plan.transactions.get()
        slot = SIPSlotOccupancy.objects.get(transaction=tx)
        edit_plan = self.staff_submission(self.plan, {"amount": "210", "status": "ended"})
        self.assertEqual(edit_plan(), 302)
        self.plan.refresh_from_db()
        tx.refresh_from_db()
        self.assertEqual((self.plan.amount, self.plan.status, tx.amount), (210, "active", 100))
        self.assertFalse(SnapshotRebuild.objects.exists())
        edit_debit = self.staff_submission(
            tx,
            {"amount": "130", "sip_plan": "", "status": "confirmed", "trade_date": str(self.tue)},
        )
        self.assertEqual(edit_debit(), 302)
        self.assertEqual(SnapshotRebuild.objects.get().from_date, self.mon)
        self.replay()
        self.assertEqual(DailySnapshot.objects.get(date=self.wed).in_transit, 130)
        self.assertEqual(self.staff_submission(tx, {"notes": "已核对"})(), 302)
        tx.refresh_from_db()
        self.assertEqual((tx.amount, tx.status, tx.notes), (130, "pending", "已核对"))
        self.assertEqual((tx.sip_plan_id, tx.trade_date), (self.plan.pk, self.mon))
        self.assertEqual(SIPSlotOccupancy.objects.get(transaction=tx), slot)
        self.assertFalse(SnapshotRebuild.objects.exists())

    def test_staff_snapshot_cannot_reverse_repair(self) -> None:
        """快照后台不得把补齐后的值覆盖成旧值。"""
        self.buy()
        settle_day(self.u, self.mon)
        snap = DailySnapshot.objects.get(user=self.u)
        self.old_form(snap, {}, lambda: self.price(self.mon, 12))
        snap.refresh_from_db()
        self.assertEqual(
            (snap.total_market_value, snap.missing_price, snap.price_dependencies.count()),
            (120, 0, 0),
        )

    def test_staff_snapshot_cannot_resurrect_cleared_row(self) -> None:
        """清空与旧快照后台表单交错时应保持账本为空。"""
        self.buy()
        self.price(self.mon, 10)
        settle_day(self.u, self.mon)
        snap = DailySnapshot.objects.get(user=self.u)
        self.old_form(snap, {}, lambda: clear_data(self.u))
        self.assertFalse(Transaction.objects.exists())
        self.assertFalse(DailySnapshot.objects.exists(), "清空后旧快照又被插入")

    def test_staff_channel_type_preserves_rename(self) -> None:
        """更改渠道分类应保留另一请求已提交的名称。"""

        def rename() -> None:
            result = self.client.patch(
                reverse("channels:channel-detail", args=[self.channel.pk]),
                {"name": "新名称"},
                content_type="application/json",
            )
            self.assertEqual(result.status_code, 200)

        self.old_form(self.channel, {"type": "broker"}, rename)
        self.channel.refresh_from_db()
        self.assertEqual(self.channel.name, "新名称")

    def test_old_channel_form_cannot_steal_new_default(self) -> None:
        """切换另一条渠道为默认也应使原默认渠道的表单过期。"""
        other = self.u.channels.create(name="新默认", type="bank")
        post = self.staff_submission(self.channel, {"type": "broker"})
        response = self.client.patch(
            reverse("channels:channel-detail", args=[other.pk]),
            {"is_default": True},
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(post(), 200)
        self.assertEqual(self.u.channels.get(is_default=True), other)

    def test_reciprocal_admin_edits_allow_log_foreign_keys(self) -> None:
        """两名管理员同时改对方的账本，日志各自引用操作人，提交时不能互等。"""
        self.u.is_staff = self.u.is_superuser = True
        self.u.save(update_fields=["is_staff", "is_superuser"])
        other = UserChannel.objects.create(user=self.operator, name="备用", type="bank")
        first = self.staff_submission(self.channel, {"name": "甲"})
        second = self.staff_submission(other, {"name": "乙"}, actor=self.client)
        gate = Gate()

        def hold_book() -> int:
            with gate.sql('INSERT INTO "django_admin_log"'):
                return first()

        self.assertEqual(gate.race(hold_book, second), (302, 302))
        self.channel.refresh_from_db()
        other.refresh_from_db()
        self.assertEqual((self.channel.name, other.name), ("甲", "乙"))
        self.assertCountEqual(
            LogEntry.objects.values_list("user_id", "object_id"),
            [(self.operator.pk, str(self.channel.pk)), (self.u.pk, str(other.pk))],
        )

    def test_staff_sync_option_preserves_theme(self) -> None:
        """更改同步开关应保留另一请求已提交的主题。"""
        pref = UserPreferences.objects.create(user=self.u)

        def theme() -> None:
            result = self.client.patch(
                reverse("preferences:preferences"),
                {"theme": "dark"},
                content_type="application/json",
            )
            self.assertEqual(result.status_code, 200)

        self.old_form(pref, {"fx_sync_enabled": ""}, theme)
        pref.refresh_from_db()
        self.assertEqual(pref.theme, "dark")

    def asset_edit(self, changes: dict[str, str]) -> None:
        """让资产变更触发器和自动扣款竞争同一计划。"""
        gate = Gate()

        def debit_first() -> str:
            with gate.sql('INSERT INTO "transactions_transaction"'):
                return self.debit()

        result, status = gate.race(debit_first, self.staff_submission(self.a, changes))
        self.assertEqual(result, "created")
        self.assertEqual(status, 302)
        self.a.refresh_from_db()
        self.assertEqual(self.a.code, "AUDIT")
        self.assertEqual(Transaction.objects.filter(sip_plan=self.plan).count(), 1)

    def test_concurrent_asset_status_only(self) -> None:
        """对照组，单独修改资产状态和扣款可以顺序完成。"""
        self.asset_edit({"status": "suspended"})
        self.assertEqual(self.a.status, "suspended")

    def test_concurrent_asset_code_and_status(self) -> None:
        """修改代码和状态的组合不能导致自动扣款死锁。"""
        self.asset_edit({"code": "NEWCODE", "status": "suspended"})
        self.assertEqual(self.a.status, "suspended")

    def test_concurrent_asset_code_and_market(self) -> None:
        """市场变更也会触发计划版本记录，提交的旧代码不能修改唯一键。"""
        self.asset_edit({"code": "NEWCODE", "market": "US"})
        self.assertEqual(self.a.market, "US")


class BookProjectionTests(BookConcurrencyCase):
    """账本多次查询与历史重算应分别读取完整版本。"""

    def consistent_response(
        self,
        url: str,
        marker: str,
        change: Callable[[], Any],
        project: Callable[[dict[str, Any]], Any],
        *,
        after: bool = True,
    ) -> None:
        """同一个 HTTP 响应应与变更前、变更后两种合法结果之一相符。"""
        gate = Gate()

        def get() -> Any:
            response = self.reader.get(url)
            self.assertEqual(response.status_code, 200)
            return project(response.json())

        def read() -> Any:
            with gate.sql(marker, after=after):
                return get()

        before = get()
        during, _ = gate.race(read, change)
        final = get()
        self.assertNotEqual(before, final)
        self.assertIn(during, (before, final))

    def test_summary_during_price_repair(self) -> None:
        """当日没有实际损益时，补前日净值不能凭空产生亏损。"""
        self.buy()
        self.price(self.tue, 10)
        settle_day(self.u, self.wed)
        self.consistent_response(
            reverse("portfolio:summary"),
            'FROM "snapshots_dailysnapshot"',
            lambda: self.price(self.wed, 12),
            lambda data: (data["total_market_value"], data["daily_gain"]),
            after=False,
        )

    def test_plan_list_during_final_confirmation(self) -> None:
        """计划状态与名额统计必须来自同一个已提交版本。"""
        self.assertEqual(self.debit(), "created")
        self.consistent_response(
            reverse("sips:plan-list"),
            'FROM "sips_sipplan"',
            self.confirm,
            lambda data: (data["results"][0]["status"], data["results"][0]["confirmed_count"]),
        )

    def test_transaction_and_history_during_void(self) -> None:
        """流水详情里的交易状态和作废历史必须一致。"""
        self.assertEqual(self.debit(), "created")
        tx = self.plan.transactions.get()

        def void() -> None:
            response = self.client.post(reverse("transactions:void", args=[tx.pk]), {})
            self.assertEqual(response.status_code, 200, response.content)

        self.consistent_response(
            reverse("transactions:detail", args=[tx.pk]),
            'FROM "transactions_transaction"',
            void,
            lambda data: (data["status"], len(data["status_changes"])),
        )

    def test_debit_during_replay(self) -> None:
        """对照组，已有重算和后到的自动扣款最终收敛到同一账本。"""
        gate = Gate()

        def recalc() -> Any:
            with gate.sql('INSERT INTO "snapshots_dailysnapshot"'):
                return recalculate_range(self.u, self.mon, self.wed)

        _, result = gate.race(recalc, self.debit)
        self.assertEqual(result, "created")
        self.replay()
        self.assertEqual(Transaction.objects.count(), 1)
        self.assertEqual(DailySnapshot.objects.get(user=self.u, date=self.wed).in_transit, 100)
        self.assertFalse(SnapshotRebuild.objects.exists())
