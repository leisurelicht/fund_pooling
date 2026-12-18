"""Plan creation, conditional edits and replay through the authenticated HTTP endpoints."""

from concurrent.futures import Future, ThreadPoolExecutor
from datetime import date, timedelta
from http import HTTPStatus
from threading import Barrier
from time import monotonic, sleep
from typing import Any
from unittest.mock import patch
from uuid import uuid4

from django.contrib.auth.models import User
from django.db import IntegrityError, connection, connections, transaction
from django.db.models.signals import post_save
from django.test import TestCase, TransactionTestCase
from django.urls import reverse
from django.utils import timezone
from rest_framework.test import APIClient

from channels.models import UserChannel
from core.tests.clients import open_page
from market_data.models import Asset
from sips.models import SIPCreateRequest, SIPPlan
from transactions.models import Transaction


class PlanWriteTests(TestCase):
    """Exercise the list, immutable identity and transitions between terms using real rows."""

    def setUp(self) -> None:
        """Start with a single owner channel and a USD product."""
        self.owner = User.objects.create_user("planner", email="planner@example.test")
        open_page(self.client, self.owner)
        self.asset = Asset.objects.create(code="USD", name="海外", type="qdii", currency="USD")
        self.channel = UserChannel.objects.create(user=self.owner, name="本账本")
        self.url = reverse("sips:plan-list")
        self.requests = reverse("sips:create-requests")
        self.base: dict[str, Any] = dict(
            asset_code=self.asset.code,
            channel_id=self.channel.pk,
            amount="500.00",
            frequency="weekly",
            deduction_day=1,
            start_date="2090-01-01",
            end_type="unlimited",
        )

    def register(self, key: str, expected: int = 201, **changes: Any) -> dict[str, Any]:
        """Register without creating a plan or scheduling a deduction."""
        response = self.client.post(
            self.requests,
            self.base | changes,
            content_type="application/json",
            headers={"Idempotency-Key": key},
        )
        self.assertEqual(response.status_code, expected, response.content)
        return response.json()

    def confirm(self, pk: str, expected: int = 201) -> dict[str, Any]:
        """Only the server-issued ID is sent on creation and replay."""
        response = self.client.post(self.url, {"request_id": pk}, content_type="application/json")
        self.assertEqual(response.status_code, expected, response.content)
        return response.json()

    def create(self, **changes: Any) -> dict[str, Any]:
        """Exercise both browser requests and return the full card."""
        request = self.register(str(uuid4()), **changes)
        return self.confirm(request["id"])

    def test_validation_ownership_and_readonly_fields(self) -> None:
        """Reject foreign/archived channels, liquidation, invalid terms and extra fields."""
        other = User.objects.create_user("other-plan", email="other-plan@example.test")
        foreign = UserChannel.objects.create(user=other, name=self.channel.name)
        archived = UserChannel.objects.create(user=self.owner, name="旧渠道", is_archived=True)
        liquid = Asset.objects.create(code="LIQ", status="liquidated")
        invalid: list[dict[str, Any]] = [
            {"asset_code": "NONE"},
            {"asset_code": liquid.code},
            {"channel_id": foreign.pk},
            {"channel_id": archived.pk},
            {"amount": 0},
            {"amount": -1},
            {"amount": "1.234"},
            {"amount": "1000000000000"},
            {"frequency": "annual"},
            {"deduction_day": 0},
            {"deduction_day": 8},
            {"frequency": "biweekly", "deduction_day": None},
            {"frequency": "monthly", "deduction_day": 29},
            {"on_non_trading": "later"},
            {"start_date": "1999-12-31"},
            {"start_date": "2026-02-29"},
            {"end_type": "bad"},
            {"end_type": "by_count"},
            {"end_type": "by_count", "end_count": 0},
            {"end_type": "by_count", "end_count": 2**31},
            {"end_type": "by_date"},
            {"end_type": "by_date", "end_date": "2089-12-31"},
            {"end_count": 3},
            {"user_id": other.pk},
            {"fee": 5},
            {"status": "paused"},
        ]
        for changes in invalid:
            with self.subTest(changes=changes):
                self.register(str(uuid4()), 400, **changes)
        self.assertFalse(SIPCreateRequest.objects.exists())
        self.assertEqual(SIPPlan.objects.count(), 0)
        self.asset.status = "suspended"
        self.asset.save()
        row = self.create(start_date="2000-01-01", end_type="by_date", end_date="2000-01-01")
        self.assertIsNone(row["next_deduction_date"])
        self.assertEqual(row["currency"], "USD")
        url = reverse("sips:plan-update", args=[row["id"]])
        for field in ("asset_code", "channel_id", "start_date", "status", "fee", "user"):
            with self.subTest(field=field):
                res = self.client.patch(url, {field: 1}, content_type="application/json")
                self.assertEqual(res.status_code, 400)
        open_page(self.client, other)
        self.assertEqual(
            self.client.patch(url, {}, content_type="application/json").status_code, 404
        )
        self.client.logout()
        self.assertEqual(self.client.post(self.url, self.base).status_code, 403)
        self.assertEqual(self.client.patch(url).status_code, 403)

    def test_switch_cycle_and_end_conditions_without_rewriting_deductions(self) -> None:
        """A partial confirmation and a pending debit survive changes to the future amount/terms."""
        row = self.create(end_type="by_count", end_count=4, on_non_trading="skip")
        plan = SIPPlan.objects.get(pk=row["id"])
        for day, status in ((1, "confirmed"), (2, "pending")):
            Transaction.objects.create(
                user=self.owner,
                channel=self.channel,
                asset=self.asset,
                sip_plan=plan,
                source="sip",
                type="buy",
                venue="otc",
                trade_date=date(2025, 12, day),
                amount=500,
                status=status,
                confirm_date=date(2025, 12, day) if day == 1 else None,
                confirmed_amount=300 if day == 1 else None,
                shares=10 if day == 1 else None,
                fee=2,
                fx_rate=7,
            )
        before = list(Transaction.objects.order_by("pk").values())
        url = reverse("sips:plan-update", args=[plan.pk])

        def edit(fields: dict[str, Any], expected: int = 200) -> dict[str, Any]:
            res = self.client.patch(url, fields, content_type="application/json")
            self.assertEqual(res.status_code, expected, res.content)
            return res.json()

        self.assertEqual(edit({"end_count": 2})["next_deduction_date"], None)
        row = edit({"frequency": "daily", "deduction_day": 22, "on_non_trading": "unused"})
        self.assertEqual((row["deduction_day"], row["on_non_trading"]), (None, "postpone"))
        self.assertEqual(
            (row["confirmed_count"], row["pending_count"], row["status"]), (1, 1, "active")
        )
        edit({"frequency": "weekly"}, 400)
        edit({"end_type": "by_date"}, 400)
        row = edit(
            {
                "frequency": "biweekly",
                "deduction_day": 7,
                "end_type": "unlimited",
                "amount": "735.23",
            }
        )
        self.assertEqual(
            (row["end_count"], row["end_date"], row["total_invested"]), (None, None, "300.00")
        )
        self.assertEqual(row["next_deduction_date"], "2090-01-02")
        row = edit(
            {
                "frequency": "monthly",
                "deduction_day": 28,
                "on_non_trading": "skip",
                "end_type": "by_date",
                "end_date": "2090-01-28",
            }
        )
        self.assertEqual((row["amount"], row["end_date"]), ("735.23", "2090-01-28"))
        version = row["version"]
        self.assertEqual(edit({"amount": "735.23"})["version"], version)
        self.assertEqual(row, self.client.get(self.url).json()["results"][0])
        SIPPlan.objects.filter(pk=plan.pk).update(status="paused")
        self.channel.is_archived = True
        self.channel.save()
        row = edit({"amount": "800"})
        self.assertEqual((row["status"], row["next_deduction_date"]), ("paused", None))
        row = edit({"end_type": "by_count", "end_count": 1})
        self.assertEqual((row["end_date"], row["status"]), (None, "ended"))
        edit({"amount": "801"}, 400)
        self.assertEqual(list(Transaction.objects.order_by("pk").values()), before)

    def test_locate_only_within_filtered_book_after_reordering(self) -> None:
        """A saved card may change pages; navigation links keep their ordinary meaning."""
        earlier = self.create(frequency="daily", start_date="2026-01-01")
        later = self.create(frequency="daily", start_date="2090-01-01")
        query = {"page_size": 1, "locate": later["id"]}
        found = self.client.get(self.url, query).json()
        self.assertEqual((found["page"], found["results"][0]["id"]), (2, later["id"]))
        self.assertEqual(
            self.client.get(found["previous"]).json()["results"][0]["id"], earlier["id"]
        )
        self.assertEqual(
            self.client.get(self.url, query | {"asset_code": "NONE"}).json()["results"], []
        )
        self.assertEqual(self.client.get(self.url, {"locate": "oops"}).status_code, 400)
        other = User.objects.create_user("locator", email="locator@example.test")
        open_page(self.client, other)
        self.assertEqual(
            self.client.get(self.url, query).json(),
            self.client.get(self.url, query | {"locate": 99999}).json(),
        )

    def test_stale_companion_fields_and_status_replay(self) -> None:
        """An edit using the old frequency receives a version conflict before date validation."""
        row = self.create(frequency="monthly", deduction_day=25)
        url = reverse("sips:plan-update", args=[row["id"]])
        headers = {"X-SIP-Plan-Version": row["version"]}
        changed = self.client.patch(
            url,
            {"frequency": "weekly", "deduction_day": 3},
            headers=headers,
            content_type="application/json",
        )
        self.assertEqual(changed.status_code, 200)
        stale = self.client.patch(
            url, {"deduction_day": 24}, headers=headers, content_type="application/json"
        )
        self.assertEqual(stale.status_code, 409)
        headers["X-SIP-Plan-Version"] = changed.json()["version"]
        paused, retry = [
            self.client.patch(
                url, {"status": "paused"}, headers=headers, content_type="application/json"
            )
            for _ in range(2)
        ]
        self.assertEqual((paused.status_code, retry.status_code), (200, 200))
        self.assertEqual(retry.json(), paused.json())
        self.assertEqual(paused.json()["deduction_day"], 3)

    def test_daily_normalization_and_distinct_creation_intents(self) -> None:
        """Replay the original intent after edits/archival, allowing intentional duplicate plans."""
        data = self.base | {"frequency": "daily", "deduction_day": "unused", "on_non_trading": None}
        key = str(uuid4())
        first = self.register(key, **data)
        self.assertEqual(first["status"], "pending")
        self.assertNotEqual(first["id"], key)
        self.assertIsNone(first["plan_id"])
        self.assertEqual(self.client.get(self.requests).json(), [first])
        self.assertEqual(self.register(key, 200, frequency="daily", amount=500), first)
        self.assertFalse(SIPPlan.objects.exists())
        row = self.confirm(first["id"])
        self.assertEqual((row["deduction_day"], row["on_non_trading"]), (None, "postpone"))
        self.create(**data)
        url = reverse("sips:plan-update", args=[row["id"]])
        self.client.patch(url, {"amount": 800}, content_type="application/json")
        self.channel.is_archived = True
        self.channel.save()
        replay = self.confirm(first["id"], 200)
        self.assertEqual(
            (replay["id"], replay["amount"]),
            (row["id"], "800.00"),
        )
        saved = self.register(key, 200, **data)
        self.assertEqual((saved["status"], saved["plan_id"]), ("completed", row["id"]))
        self.assertEqual(saved["terms"]["amount"], "500.00")
        self.assertEqual(self.client.get(self.requests).json(), [])
        self.register(key, 409, **(data | {"amount": 750}))
        detail = reverse("sips:create-request", args=[first["id"]])
        self.assertEqual(self.client.delete(detail).status_code, 409)
        self.assertEqual(self.client.get(detail).json(), saved)
        self.assertEqual(SIPPlan.objects.count(), 2)

    def test_request_contract_and_owner_isolation(self) -> None:
        """A stale tab, another account or the old direct POST cannot confirm this intent."""
        key = str(uuid4())
        for headers in ({}, {"Idempotency-Key": "invalid"}):
            response = self.client.post(
                self.requests, self.base, content_type="application/json", headers=headers
            )
            self.assertEqual(response.status_code, 400)
        first = self.register(key)
        pk = first["id"]
        detail = reverse("sips:create-request", args=[pk])
        for body in (self.base, {"request_id": pk, "amount": "600.00"}):
            self.assertEqual(
                self.client.post(self.url, body, content_type="application/json").status_code, 400
            )
        self.confirm(key, 404)
        self.register(key, 409, amount=501)
        self.assertEqual(self.client.get(detail).json(), first)
        self.assertIn("no-store", self.client.get(self.requests)["Cache-Control"])
        other = User.objects.create_user("other-intent", email="other-intent@example.test")
        open_page(self.client, other)
        self.assertEqual(self.client.get(self.requests).json(), [])
        self.assertEqual(self.client.get(detail).status_code, 404)
        self.assertEqual(self.client.delete(detail).status_code, 404)
        self.confirm(pk, 404)
        own = UserChannel.objects.create(user=other, name="银行")
        second = self.register(key, channel_id=own.pk)
        self.assertNotEqual(second["id"], pk)
        stale = {"X-User-Id": str(self.owner.pk)}
        self.assertEqual(self.client.get(self.requests, headers=stale).status_code, 403)
        self.assertEqual(self.client.delete(detail, headers=stale).status_code, 403)
        self.assertEqual(
            self.client.post(self.url, {"request_id": second["id"]}, headers=stale).status_code, 403
        )
        self.assertFalse(SIPPlan.objects.exists())

    def test_cancel_and_expiry_are_terminal(self) -> None:
        """A lost cancellation reply can be retried without reviving a submitted key."""
        key = str(uuid4())
        first = self.register(key)
        second_key = str(uuid4())
        second = self.register(second_key)
        detail = reverse("sips:create-request", args=[first["id"]])
        for _ in range(2):
            self.assertEqual(self.client.delete(detail).json()["status"], "cancelled")
        self.assertEqual(self.register(key, 200)["status"], "cancelled")
        self.confirm(first["id"], 409)
        self.assertEqual(self.client.get(self.requests).json(), [second])
        SIPCreateRequest.objects.filter(pk=second["id"]).update(
            expires_at=timezone.now() - timedelta(seconds=1)
        )
        self.assertEqual(self.client.get(self.requests).json(), [])
        self.assertEqual(self.register(second_key, 200)["status"], "expired")
        self.confirm(second["id"], 409)
        self.assertFalse(SIPPlan.objects.exists())
        self.create()
        self.assertEqual(SIPPlan.objects.count(), 1)

    def test_check_targets_again_and_rollback_both_writes(self) -> None:
        """If a channel changes or building the card fails, the intent remains recoverable."""
        first = self.register(str(uuid4()))
        pk = first["id"]
        self.channel.is_archived = True
        self.channel.save()
        self.confirm(pk, 400)
        self.channel.is_archived = False
        self.channel.save()
        self.asset.currency = "CNY"
        self.asset.save()
        self.confirm(pk, 409)
        self.asset.currency = "USD"
        self.asset.save()
        with (
            patch("sips.views.plan_row", side_effect=RuntimeError("rollback")),
            self.assertRaises(RuntimeError),
        ):
            self.confirm(pk)
        self.assertFalse(SIPPlan.objects.exists())
        self.assertEqual(self.client.get(self.requests).json(), [first])
        self.confirm(pk)
        self.assertEqual(self.client.get(self.requests).json(), [])

    def test_receipt_constraint_failure_rolls_back_plan_and_allows_retry(self) -> None:
        """关联回执违反数据库约束时，不应留下孤立计划，也不能消耗原请求。"""
        intent = self.register(str(uuid4()))
        pk = intent["id"]

        def cancel_after_insert(**_kwargs: Any) -> None:
            # 在计划已插入、尚未关联时制造互斥状态，让 PostgreSQL 拒绝实际的关联写入。
            SIPCreateRequest.objects.filter(pk=pk).update(cancelled_at=timezone.now())

        post_save.connect(cancel_after_insert, sender=SIPPlan)
        try:
            with (
                self.assertLogs("django.request", level="ERROR"),
                self.assertRaisesRegex(IntegrityError, "sip_request_single_outcome"),
            ):
                self.confirm(pk)
        finally:
            post_save.disconnect(cancel_after_insert, sender=SIPPlan)

        self.assertFalse(SIPPlan.objects.exists())
        self.assertEqual(self.client.get(self.requests).json(), [intent])
        created = self.confirm(pk)
        self.assertEqual(self.confirm(pk, 200)["id"], created["id"])
        self.assertEqual(SIPCreateRequest.objects.get(pk=pk).plan_id, SIPPlan.objects.get().pk)

    def test_removed_targets_cannot_be_substituted(self) -> None:
        """未确认的请求不阻止删除渠道，也不能复用同名渠道或重建的同代码资产。"""
        first = self.register(str(uuid4()))
        self.asset.delete()
        Asset.objects.create(code="USD", name="海外", type="qdii", currency="USD")
        self.confirm(first["id"], 409)
        second = self.register(str(uuid4()))
        self.channel.delete()
        UserChannel.objects.create(user=self.owner, name="本账本")
        self.confirm(second["id"], 400)
        self.assertFalse(SIPPlan.objects.exists())
        self.assertEqual(self.client.get(self.requests).json(), [second, first])


class ConcurrentPlanWrites(TransactionTestCase):
    """Test the book/plan locks through independently committed HTTP requests."""

    def setUp(self) -> None:
        """各连接使用同一账本和资产，每次登记仍有独立的请求键。"""
        self.user = User.objects.create_user("race-plan", email="race-plan@example.test")
        self.asset = Asset.objects.create(code="PLAN")
        channel = UserChannel.objects.create(user=self.user, name="渠道")
        self.body: dict[str, Any] = {
            "asset_code": self.asset.code,
            "channel_id": channel.pk,
            "frequency": "daily",
            "start_date": "2026-01-01",
            "amount": 500,
            "end_type": "unlimited",
        }
        self.api = APIClient()
        open_page(self.api, self.user)
        self.plan_url = reverse("sips:plan-list")

    def register(self) -> SIPCreateRequest:
        """通过登记接口取得待确认请求和服务端确定的到期时间。"""
        response = self.api.post(
            reverse("sips:create-requests"),
            self.body,
            format="json",
            headers={"Idempotency-Key": str(uuid4())},
        )
        self.assertEqual(response.status_code, 201, response.content)
        return SIPCreateRequest.objects.get(pk=response.json()["id"])

    def test_confirmation_expires_while_waiting_for_asset_lock(self) -> None:
        """确认发起时仍有效，取得共享资产锁时已到期，必须拒绝创建。"""
        intent = self.register()
        pid: Future[int] = Future()

        def confirm() -> tuple[int, dict[str, Any]]:
            client = APIClient()
            open_page(client, self.user)
            try:
                with connection.cursor() as cursor:
                    cursor.execute("SELECT pg_backend_pid()")
                    pid.set_result(cursor.fetchone()[0])
                response = client.post(self.plan_url, {"request_id": str(intent.pk)}, format="json")
                return response.status_code, response.json()
            finally:
                connections.close_all()

        with patch("sips.models.timezone") as clock, ThreadPoolExecutor(max_workers=1) as worker:
            clock.now.return_value = intent.expires_at - timedelta(seconds=1)
            with transaction.atomic(), connection.cursor() as cursor:
                Asset.objects.select_for_update().get(pk=self.asset.pk)
                pending = worker.submit(confirm)
                waiting_pid = pid.result(timeout=5)
                # 只在 PostgreSQL 确认当前连接阻塞了确认请求后推进时钟。
                deadline = monotonic() + 5
                while True:
                    cursor.execute(
                        "SELECT pg_backend_pid() = ANY(pg_blocking_pids(%s))", [waiting_pid]
                    )
                    if cursor.fetchone()[0]:
                        break
                    self.assertFalse(pending.done(), "确认请求未等待资产锁")
                    self.assertLess(monotonic(), deadline, "未观察到资产锁等待")
                    sleep(0.01)
                clock.now.return_value = intent.expires_at

            status, body = pending.result(timeout=5)
            self.assertEqual(status, 409, body)
            self.assertIn(SIPCreateRequest.Status.EXPIRED.label, body["detail"])
            intent.refresh_from_db()
            self.assertEqual(intent.status, SIPCreateRequest.Status.EXPIRED)
            self.assertIsNone(intent.plan_id)
            self.assertFalse(SIPPlan.objects.exists())

    def test_confirm_competes_with_abandon_and_book_clear(self) -> None:
        """两个连接竞速，放弃和完成互斥，清空提交后永远不能再确认旧编号。"""
        barrier = Barrier(2)

        def send(method: str, path: str, body: dict[str, Any]) -> int:
            worker = APIClient()
            open_page(worker, self.user)
            try:
                barrier.wait(timeout=5)
                return int(getattr(worker, method)(path, body, format="json").status_code)
            finally:
                connections.close_all()

        for action in ("cancel", "clear"):
            pk = str(self.register().pk)
            confirmation = {"request_id": pk}
            with ThreadPoolExecutor(max_workers=2) as workers:
                confirm = workers.submit(send, "post", self.plan_url, confirmation)
                if action == "cancel":
                    cancel = workers.submit(
                        send, "delete", reverse("sips:create-request", args=[pk]), {}
                    )
                    codes = (confirm.result(timeout=10), cancel.result(timeout=10))
                    self.assertIn(codes, ((201, 409), (409, 200)))
                    saved = codes[0] == HTTPStatus.CREATED
                    self.assertEqual(SIPPlan.objects.exists(), saved)
                    self.assertEqual(
                        self.api.post(self.plan_url, confirmation, format="json").status_code,
                        200 if saved else 409,
                    )
                else:
                    clear = workers.submit(
                        send,
                        "post",
                        reverse("data_management:clear"),
                        {"confirm_text": "确认删除", "user_id": self.user.pk},
                    )
                    self.assertEqual(clear.result(timeout=10), 200)
                    self.assertIn(confirm.result(timeout=10), (201, 404))
                    self.assertEqual(
                        self.api.post(self.plan_url, confirmation, format="json").status_code, 404
                    )
                    self.assertFalse(SIPCreateRequest.objects.exists())
                    self.assertFalse(SIPPlan.objects.exists())

    def test_concurrent_create_and_conflicting_edits(self) -> None:
        """Create retries save once; competing edits and lifecycle actions serialize."""
        key = str(uuid4())
        barrier = Barrier(2)

        def send(
            method: str, data: dict[str, Any], headers: dict[str, str]
        ) -> tuple[int, dict[str, Any]]:
            client = APIClient()
            open_page(client, self.user)
            try:
                barrier.wait(timeout=5)
                res = getattr(client, method)(url, data, format="json", headers=headers)
                return res.status_code, res.json()
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=2) as workers:
            url = reverse("sips:create-requests")
            registrations = [
                workers.submit(send, "post", self.body, {"Idempotency-Key": key}) for _ in range(2)
            ]
            registered, replayed = [job.result(timeout=10) for job in registrations]
            self.assertCountEqual([registered[0], replayed[0]], [200, 201])
            self.assertEqual(registered[1], replayed[1])
            url = self.plan_url
            creates = [
                workers.submit(send, "post", {"request_id": registered[1]["id"]}, {})
                for _ in range(2)
            ]
            first, retry = [job.result(timeout=10) for job in creates]
            self.assertCountEqual([first[0], retry[0]], [200, 201])
            self.assertEqual(first[1], retry[1])
            row = first[1]
            url = reverse("sips:plan-update", args=[row["id"]])
            headers = {"X-SIP-Plan-Version": row["version"]}
            edits = [
                workers.submit(send, "patch", {"amount": amount}, headers) for amount in (300, 400)
            ]
            self.assertCountEqual([job.result(timeout=10)[0] for job in edits], [200, 409])
            current = SIPPlan.objects.get()
            headers = {"X-SIP-Plan-Version": current.updated_at.isoformat()}
            actions = [
                workers.submit(send, "patch", {"status": target}, headers)
                for target in ("paused", "ended")
            ]
            codes = sorted(job.result(timeout=10)[0] for job in actions)
            current.refresh_from_db()
            self.assertEqual(codes, [200, 400 if current.status == "ended" else 409])
        self.assertEqual(SIPPlan.objects.count(), 1)
        self.assertIn(SIPPlan.objects.get().amount, (300, 400))
