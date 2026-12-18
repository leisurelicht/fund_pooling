"""预置目录、用户配置与个人账本之间的边界。"""

from datetime import date
from io import StringIO
from typing import Any
from uuid import uuid4

from django.contrib.auth.models import User
from django.core.exceptions import ValidationError
from django.core.management import call_command
from django.db import IntegrityError, transaction
from django.db.models.deletion import ProtectedError
from django.test import TestCase
from django.urls import reverse
from rest_framework.test import APIClient

from channels.models import Channel, UserChannel
from core.tests.clients import open_page
from market_data.models import Asset
from portfolio.domain.position import calculate_positions
from sips.models import SIPPlan
from snapshots.models import DailySnapshot
from transactions.models import Transaction


class PresetTests(TestCase):
    """两个账户共用同一平台，所有可写数据留在各自的账本。"""

    def setUp(self) -> None:
        """用独立平台测试，避免依赖其他事务测试对初始目录的清空顺序。"""
        self.owner = User.objects.create_user("owner", email="owner@example.test")
        self.peer = User.objects.create_user("peer", email="peer@example.test")
        self.api = APIClient()
        open_page(self.api, self.owner)
        self.preset = Channel.objects.create(name="测试银行", type="bank")
        self.catalog = reverse("channels:preset-list")
        self.url = reverse("channels:channel-list")

    def add(self, **fields: Any) -> dict[str, Any]:
        """添加当前测试平台，返回用户渠道。"""
        response = self.api.post(self.url, {"preset_id": self.preset.pk, **fields}, format="json")
        self.assertEqual(response.status_code, 201, response.content)
        return response.json()

    def entry(self) -> dict[str, Any]:
        """目录中每个平台只返回一条。"""
        with self.assertNumQueries(1):
            response = self.api.get(self.catalog)
        self.assertEqual(response.status_code, 200, response.content)
        entries = [row for row in response.json() if row["id"] == self.preset.pk]
        self.assertEqual(len(entries), 1)
        return entries[0]

    def test_catalog_is_read_only_and_scoped(self) -> None:
        """公开平台有独立身份，目录只显示当前用户的关联状态。"""
        self.assertEqual(APIClient().get(self.catalog).status_code, 403)
        self.assertEqual(self.api.post(self.catalog, {"name": "新增"}).status_code, 405)
        self.assertEqual(
            self.entry(),
            {
                "id": self.preset.pk,
                "name": "测试银行",
                "type": "bank",
                "user_channel_id": None,
                "is_archived": False,
            },
        )
        mine = self.add(alias=" 家用卡 ")
        self.assertEqual(mine["name"], "家用卡")
        self.assertEqual(mine["alias"], "家用卡")
        self.assertEqual(mine["preset_name"], "测试银行")
        self.assertEqual(mine["type"], "bank")
        self.assertTrue(mine["is_default"])
        self.assertEqual(self.entry()["user_channel_id"], mine["id"])
        open_page(self.api, self.peer)
        self.assertIsNone(self.entry()["user_channel_id"])
        self.assertEqual(self.api.get(self.url).json()["count"], 0)
        theirs = self.add()
        self.assertNotEqual(theirs["id"], mine["id"])
        self.assertEqual(theirs["name"], "测试银行")
        self.assertEqual(theirs["alias"], "")
        self.assertTrue(theirs["is_default"])
        self.assertEqual(self.entry()["user_channel_id"], theirs["id"])
        self.assertEqual(self.api.get(f"{self.url}{mine['id']}/").status_code, 404)
        self.assertEqual(self.api.delete(f"{self.url}{mine['id']}/").status_code, 404)
        self.assertEqual(self.preset.subscriptions.count(), 2)
        with self.assertRaises(ProtectedError):
            self.preset.delete()

    def test_private_records_never_enter_catalog(self) -> None:
        """与预置同名也保留私有身份，类型和名称由本人编辑。"""
        private = self.api.post(self.url, {"name": self.preset.name, "type": "direct"}).json()
        self.assertIsNone(private["preset_id"])
        self.assertIsNone(private["preset_name"])
        self.assertEqual(private["alias"], "")
        self.assertIsNone(self.entry()["user_channel_id"])
        url = f"{self.url}{private['id']}/"
        edited = self.api.patch(url, {"name": "只属于本人", "type": "broker"}).json()
        self.assertEqual(edited["type"], "broker")
        self.assertEqual(edited["name"], "只属于本人")
        self.assertFalse(Channel.objects.filter(name="只属于本人").exists())
        self.assertEqual(self.api.patch(url, {"preset_id": self.preset.pk}).status_code, 400)
        self.assertEqual(self.api.patch(url, {"alias": "越界"}).status_code, 400)
        open_page(self.api, self.peer)
        self.assertNotContains(self.api.get(self.catalog), "只属于本人")
        self.assertNotContains(self.api.get(self.url), "只属于本人")

    def test_adding_twice_restoring_and_removing(self) -> None:
        """已有绑定即使归档也不能重复添加，恢复后继续使用原 ID。"""
        mine = self.add()
        url = f"{self.url}{mine['id']}/"
        payload = {"preset_id": self.preset.pk}
        self.assertEqual(self.api.post(self.url, payload).status_code, 409)
        self.assertEqual(self.api.patch(url, {"is_archived": True}).status_code, 200)
        self.assertTrue(self.entry()["is_archived"])
        self.assertEqual(self.api.get(self.url, {"include_archived": "0"}).json()["count"], 0)
        self.assertContains(self.api.post(self.url, payload), "归档", status_code=409)
        restored = self.api.patch(url, {"is_archived": False}).json()
        self.assertEqual(restored, mine)
        self.assertEqual(self.api.delete(url).status_code, 204)
        self.assertIsNone(self.entry()["user_channel_id"])
        self.assertNotEqual(self.add()["id"], mine["id"])

    def test_sources_and_alias_validation(self) -> None:
        """不能通过用户接口修改平台，且已有渠道的来源不可替换。"""
        for payload in (
            {},
            {"type": "bank"},
            {"name": "没有类型"},
            {"preset_id": -1},
            {"preset_id": self.preset.pk + 100000},
            {"preset_id": self.preset.pk, "name": "新名"},
            {"preset_id": self.preset.pk, "type": "direct"},
            {"preset_id": self.preset.pk, "alias": "名" * 65},
        ):
            with self.subTest(payload=payload):
                self.assertEqual(self.api.post(self.url, payload, format="json").status_code, 400)
        row = self.add()
        url = f"{self.url}{row['id']}/"
        for changes in ({"type": "direct"}, {"name": "新名"}, {"preset_id": self.preset.pk}):
            self.assertEqual(self.api.patch(url, changes).status_code, 400)
        self.assertEqual(self.api.patch(url, {"alias": "自己的别名"}).json()["name"], "自己的别名")
        self.preset.name = "平台新名"
        self.preset.type = Channel.Type.BROKER
        self.preset.save()
        updated = self.api.get(url).json()
        self.assertEqual(updated["name"], "自己的别名")
        self.assertEqual(updated["preset_name"], "平台新名")
        self.assertEqual(updated["type"], "broker")
        self.assertEqual(self.api.patch(url, {"alias": " "}).json()["name"], "平台新名")

    def test_display_order_and_list_query_count(self) -> None:
        """按实际展示值分页，引用状态及目录不产生逐条查询。"""
        self.add()
        for name in ("Z", "A", "M"):
            preset = Channel.objects.create(name=name, type="bank")
            UserChannel.objects.create(user=self.owner, preset=preset)
        UserChannel.objects.create(user=self.owner, name="B", type="direct")
        with self.assertNumQueries(2):
            rows = self.api.get(self.url).json()["results"]
        self.assertEqual([row["name"] for row in rows], ["测试银行", "A", "B", "M", "Z"])

    def test_storage_guards(self) -> None:
        """通过 ORM 写入也受唯一绑定、私有名称和归档默认互斥约束。"""
        self.add()
        # 只有重复绑定用已有渠道的用户，其他用空账本，避免另一个唯一约束掩盖错误。
        for owner, values in (
            (self.owner, {"preset": self.preset}),
            (self.peer, {"name": "", "type": "bank"}),
            (self.peer, {"name": "异常", "type": "bank", "is_archived": True, "is_default": True}),
            (self.peer, {"preset": self.preset, "type": "direct"}),
        ):
            with (
                self.subTest(values=values),
                self.assertRaises(IntegrityError),
                transaction.atomic(),
            ):
                UserChannel.objects.create(user=owner, **values)

    def test_ledger_references_and_clear(self) -> None:
        """交易、定投、持仓和导出使用个人主键及展示名称，清空不影响公共目录。"""
        row = self.add()
        mine = UserChannel.objects.get(pk=row["id"])
        peer = UserChannel.objects.create(user=self.peer, preset=self.preset, name="另一账户")
        asset = Asset.objects.create(code="PRESET", type="index")
        day = date(2026, 1, 5)
        order = dict(
            asset_code=asset.code, venue="otc", type="buy", trade_date=str(day), amount=100
        )
        plan = dict(
            asset_code=asset.code,
            amount=100,
            frequency="daily",
            start_date="2090-01-01",
            end_type="unlimited",
        )
        for endpoint, fields in (("transactions:list", order), ("sips:create-requests", plan)):
            url = reverse(endpoint)
            headers = (
                {"Idempotency-Key": str(uuid4())} if endpoint == "sips:create-requests" else {}
            )
            self.assertEqual(
                self.api.post(
                    url, {**fields, "channel_id": peer.pk}, format="json", headers=headers
                ).status_code,
                400,
            )
            response = self.api.post(
                url, {**fields, "channel_id": mine.pk}, format="json", headers=headers
            )
            self.assertEqual(response.status_code, 201, response.content)
            self.assertEqual(response.json()["channel_name"], self.preset.name)
            if endpoint == "sips:create-requests":
                confirmed = self.api.post(
                    reverse("sips:plan-list"), {"request_id": response.json()["id"]}, format="json"
                )
                self.assertEqual(confirmed.status_code, 201, confirmed.content)
                self.assertEqual(confirmed.json()["channel_name"], self.preset.name)
        self.assertEqual(SIPPlan.objects.get().channel, mine)
        self.assertEqual(Transaction.objects.get().channel, mine)
        Transaction.objects.create(
            user=self.owner,
            asset=asset,
            channel=mine,
            type="buy",
            venue="otc",
            status="confirmed",
            trade_date=day,
            confirm_date=day,
            confirmed_amount=100,
            amount=100,
            shares=10,
        )
        mine_url = f"{self.url}{mine.pk}/"
        self.assertTrue(self.api.patch(mine_url, {"alias": "工资卡"}).json()["is_used"])
        self.assertEqual(self.api.delete(mine_url).status_code, 409)
        holdings, _ = calculate_positions(self.owner, day)
        self.assertEqual(holdings[0].channel_name, "工资卡")
        self.assertEqual(holdings[0].channel_id, mine.pk)
        self.assertContains(self.api.get(reverse("transactions:export")), "工资卡")
        for endpoint in ("transactions:list", "sips:plan-list"):
            rows = self.api.get(reverse(endpoint)).json()["results"]
            self.assertTrue(rows)
            self.assertTrue(
                all(r["channel_name"] == "工资卡" and r["channel_id"] == mine.pk for r in rows)
            )
        clear = self.api.post(
            reverse("data_management:clear"),
            {"confirm_text": "确认删除", "user_id": self.owner.pk},
            format="json",
        )
        self.assertEqual(clear.json()["channels"], 1)
        self.assertEqual(clear.json()["sip_create_requests"], 1)
        self.assertFalse(self.owner.channels.exists())
        self.assertEqual(self.preset.subscriptions.get(), peer)
        self.assertIsNone(self.entry()["user_channel_id"])

    def test_plan_channel_validation(self) -> None:
        """同一平台的不同用户配置不能互用，归档不阻止维护已有定投。"""
        mine = UserChannel.objects.create(user=self.owner, preset=self.preset)
        asset = Asset.objects.create(code="PLAN", type="index")
        existing = SIPPlan.objects.create(
            user=self.owner,
            asset=asset,
            channel=mine,
            amount=100,
            start_date=date(2026, 1, 5),
            frequency="daily",
        )
        with self.assertRaisesMessage(ValidationError, "自己的渠道"):
            SIPPlan(user=self.peer, channel=mine).clean()
        mine.is_archived = True
        mine.save(update_fields=["is_archived"])
        with self.assertRaisesMessage(ValidationError, "未归档"):
            SIPPlan(user=self.owner, channel=mine).clean()
        existing.refresh_from_db()
        existing.clean()

    def test_demo_reuses_preset_with_alias(self) -> None:
        """演示账本可重复生成，复用个人配置，不将私有名称发布到目录。"""
        platform, _ = Channel.objects.get_or_create(name="南方基金", defaults={"type": "direct"})
        mine = UserChannel.objects.create(user=self.owner, preset=platform, name="我的南方")
        for reset in (False, False, True):
            call_command(
                "seed_demo_holdings", username=self.owner.username, reset=reset, stdout=StringIO()
            )
            snapshot = DailySnapshot.objects.get(user=self.owner)
            self.assertIn(snapshot.date.isoformat(), snapshot.return_inputs)
        self.assertEqual(self.owner.channels.count(), 4)
        self.assertTrue(mine.transactions.exists())
        self.assertTrue(self.owner.channels.get(is_default=True))
