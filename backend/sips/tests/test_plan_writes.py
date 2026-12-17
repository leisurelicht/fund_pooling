"""Plan creation, conditional edits and replay through the authenticated HTTP endpoints."""

from concurrent.futures import ThreadPoolExecutor
from datetime import date
from threading import Barrier
from typing import Any
from uuid import uuid4

from django.contrib.auth.models import User
from django.db import connections
from django.test import TestCase, TransactionTestCase
from django.urls import reverse
from rest_framework.test import APIClient

from channels.models import UserChannel
from market_data.models import Asset
from sips.models import SIPPlan
from transactions.models import Transaction


class PlanWriteTests(TestCase):
    """Exercise the list, immutable identity and transitions between terms using real rows."""

    def setUp(self) -> None:
        """Start with a single owner channel and a USD product."""
        self.owner = User.objects.create_user("planner", email="planner@example.test")
        self.client.force_login(self.owner)
        self.asset = Asset.objects.create(code="USD", name="海外", type="qdii", currency="USD")
        self.channel = UserChannel.objects.create(user=self.owner, name="本账本")
        self.url = reverse("sips:plan-list")
        self.base: dict[str, Any] = dict(
            asset_code=self.asset.code,
            channel_id=self.channel.pk,
            amount="500.00",
            frequency="weekly",
            deduction_day=1,
            start_date="2090-01-01",
            end_type="unlimited",
        )

    def create(self, **changes: Any) -> dict[str, Any]:
        """Send a normal browser-shaped POST and return the full card."""
        response = self.client.post(self.url, self.base | changes, content_type="application/json")
        self.assertEqual(response.status_code, 201, response.content)
        return response.json()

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
                res = self.client.post(
                    self.url, self.base | changes, content_type="application/json"
                )
                self.assertEqual(res.status_code, 400)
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
        self.client.force_login(other)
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
        self.client.force_login(other)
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
        headers = {"Idempotency-Key": str(uuid4())}
        first = self.client.post(self.url, data, headers=headers, content_type="application/json")
        self.assertEqual(first.status_code, 201)
        row = first.json()
        self.assertEqual((row["deduction_day"], row["on_non_trading"]), (None, "postpone"))
        self.create(**data)
        url = reverse("sips:plan-update", args=[row["id"]])
        self.client.patch(url, {"amount": 800}, content_type="application/json")
        self.channel.is_archived = True
        self.channel.save()
        replay = self.client.post(self.url, data, headers=headers, content_type="application/json")
        self.assertEqual(
            (replay.status_code, replay.json()["id"], replay.json()["amount"]),
            (200, row["id"], "800.00"),
        )
        different = self.client.post(
            self.url, data | {"amount": 750}, headers=headers, content_type="application/json"
        )
        self.assertEqual(different.status_code, 409)
        self.assertEqual(SIPPlan.objects.count(), 2)

    def test_key_lookup_finds_only_this_books_saved_intent(self) -> None:
        """A lost response can be checked without creating or confusing an identical plan."""
        key = str(uuid4())
        query = {"create_request_id": key}
        self.assertEqual(self.client.get(self.url, query).json()["count"], 0)
        self.create()
        response = self.client.post(
            self.url, self.base, headers={"Idempotency-Key": key}, content_type="application/json"
        )
        self.assertEqual(response.status_code, 201)
        found = self.client.get(self.url, query).json()
        self.assertEqual((found["count"], found["results"]), (1, [response.json()]))
        self.assertEqual(SIPPlan.objects.count(), 2)
        other = User.objects.create_user("other-intent", email="other-intent@example.test")
        self.client.force_login(other)
        self.assertEqual(self.client.get(self.url, query).json()["count"], 0)
        self.assertEqual(
            self.client.get(self.url, {"create_request_id": "invalid"}).status_code, 400
        )


class ConcurrentPlanWrites(TransactionTestCase):
    """Test the book/plan locks through independently committed HTTP requests."""

    def test_concurrent_create_and_conflicting_edits(self) -> None:
        """Create retries save once; competing edits and lifecycle actions serialize."""
        user = User.objects.create_user("race-plan", email="race-plan@example.test")
        asset = Asset.objects.create(code="PLAN")
        channel = UserChannel.objects.create(user=user, name="渠道")
        body = dict(
            asset_code=asset.code,
            channel_id=channel.pk,
            frequency="daily",
            start_date="2026-01-01",
            amount=500,
            end_type="unlimited",
        )
        key = str(uuid4())
        url = reverse("sips:plan-list")
        barrier = Barrier(2)

        def send(
            method: str, data: dict[str, Any], headers: dict[str, str]
        ) -> tuple[int, dict[str, Any]]:
            client = APIClient()
            client.force_authenticate(user)
            try:
                barrier.wait(timeout=5)
                res = getattr(client, method)(url, data, format="json", headers=headers)
                return res.status_code, res.json()
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=2) as workers:
            creates = [
                workers.submit(send, "post", body, {"Idempotency-Key": key}) for _ in range(2)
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
