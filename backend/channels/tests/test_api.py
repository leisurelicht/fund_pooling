import datetime as dt
import json
from decimal import Decimal
from typing import Any

from django.contrib.auth.models import User
from django.test import TestCase
from django.urls import reverse

from channels.models import UserChannel
from core.tests.clients import open_page
from market_data.models import Asset
from sips.models import SIPPlan
from transactions.models import Transaction


class ChannelApiTests(TestCase):
    """渠道接口：默认渠道互斥、归档顺延与删除引用检查。"""

    def setUp(self) -> None:
        """登录一个普通用户。"""
        self.user = User.objects.create_user(
            "tester", email="tester@example.com", password="pw-123456"
        )
        open_page(self.client, self.user)
        self.list_url = reverse("channels:channel-list")

    def create_channel(self, name: str) -> dict[str, Any]:
        """通过接口新建渠道并返回响应体。"""
        response = self.client.post(self.list_url, {"name": name, "type": "third_party"})
        self.assertEqual(response.status_code, 201, response.content)
        return response.json()

    def detail_url(self, channel_id: int) -> str:
        """渠道详情地址。"""
        return reverse("channels:channel-detail", args=[channel_id])

    def patch_channel(self, channel_id: int, payload: dict[str, Any]) -> Any:
        """以 JSON 方式 PATCH 渠道，返回响应。"""
        return self.client.patch(
            self.detail_url(channel_id),
            json.dumps(payload),
            content_type="application/json",
        )

    def test_first_channel_becomes_default(self) -> None:
        """第一个渠道自动成为默认。"""
        self.assertTrue(self.create_channel("支付宝")["is_default"])

    def test_stale_tab_cannot_read_or_change_the_new_sessions_channels(self) -> None:
        """另一标签页更换账号后，旧页面连新账号的预置关联状态也不能读取。"""
        stale = {"X-User-Id": str(self.user.pk)}
        other = User.objects.create_user("other", email="other@example.com")
        open_page(self.client, other)
        current = {"X-User-Id": str(other.pk)}
        created = self.client.post(
            self.list_url, {"name": "原渠道", "type": "bank"}, headers=current
        )
        self.assertEqual(created.status_code, 201)
        detail = self.detail_url(created.json()["id"])
        for method, url, data in (
            ("GET", reverse("channels:preset-list"), None),
            ("GET", self.list_url, None),
            ("GET", detail, None),
            ("POST", self.list_url, {"name": "误建", "type": "bank"}),
            ("PUT", detail, {"name": "误改", "type": "direct"}),
            ("PATCH", detail, {"is_archived": True}),
            ("DELETE", detail, None),
        ):
            with self.subTest(method=method, url=url):
                response = self.client.generic(
                    method, url, json.dumps(data) if data else "", "application/json", headers=stale
                )
                self.assertEqual(response.status_code, 403)
                self.assertIn("账号已变化", response.json()["detail"])
        self.assertFalse(self.user.channels.exists())
        rows = self.client.get(self.list_url, headers=current).json()["results"]
        self.assertEqual(rows, [created.json()])

    def test_list_keeps_first_default_and_excludes_other_books(self) -> None:
        """按默认优先再按名称排序，其他用户的渠道不影响列表和默认。"""
        other = User.objects.create_user("other", email="other@example.com")
        UserChannel.objects.create(user=other, name="另一账本", type="bank", is_default=True)
        self.assertEqual(self.client.get(self.list_url).json()["count"], 0)
        first = self.create_channel("支付宝")
        second = self.create_channel("天天基金")
        self.assertTrue(first["is_default"])
        self.assertFalse(second["is_default"])
        data = self.client.get(self.list_url).json()
        self.assertEqual(data["results"], [first, second])
        self.assertEqual(data["count"], 2)
        self.assertIsNone(data["next"])
        self.assertIsNone(data["previous"])

    def test_archived_names_can_be_reused_and_paginated(self) -> None:
        """同名归档渠道仍能分页查看，兼容录入下拉框使用的 1/0 筛选。"""
        first = self.create_channel("Z")
        old = self.create_channel("A")
        self.patch_channel(old["id"], {"is_archived": True})
        new = self.create_channel("A")
        self.assertNotEqual(old["id"], new["id"])
        for flag in ({}, {"include_archived": "1"}, {"include_archived": "true"}):
            params = {**flag, "page_size": "2"}
            start = self.client.get(self.list_url, params).json()
            end = self.client.get(self.list_url, {**params, "page": "2"}).json()
            self.assertEqual(start["count"], 3)
            self.assertEqual(start["results"], [first, {**old, "is_archived": True}])
            self.assertEqual(end["results"], [new])
            self.assertIn("page=2", start["next"])
            self.assertIsNotNone(end["previous"])
        for value in ("0", "false"):
            active = self.client.get(self.list_url, {"include_archived": value}).json()
            self.assertEqual(active["results"], [first, new])

    def test_channel_types_name_limit_and_page_size(self) -> None:
        """四种渠道类型可用，名称必填且至多 64 个字符，分页遵守账本上限。"""
        for kind in ("third_party", "bank", "broker", "direct"):
            data = {"name": kind * 2, "type": kind}
            response = self.client.post(self.list_url, data)
            self.assertEqual(response.status_code, 201)
            self.assertEqual(response.json()["type"], kind)
        self.assertEqual(self.create_channel("基" * 64)["name"], "基" * 64)
        for name, kind in ((" ", "bank"), ("基" * 65, "bank"), ("基金", "other")):
            response = self.client.post(self.list_url, {"name": name, "type": kind})
            self.assertEqual(response.status_code, 400)
        UserChannel.objects.bulk_create(
            [UserChannel(user=self.user, name=str(i), type="bank") for i in range(100)]
        )
        default = self.client.get(self.list_url).json()
        maximum = self.client.get(self.list_url, {"page_size": "200"}).json()
        self.assertEqual(default["count"], 105)
        self.assertEqual(len(default["results"]), 20)
        self.assertEqual(len(maximum["results"]), 100)

    def test_setting_default_clears_previous(self) -> None:
        """设新默认时自动取消旧默认。"""
        first = self.create_channel("支付宝")
        second = self.create_channel("天天基金")

        response = self.patch_channel(second["id"], {"is_default": True})

        self.assertEqual(response.status_code, 200, response.content)
        self.assertFalse(UserChannel.objects.get(pk=first["id"]).is_default)
        self.assertTrue(UserChannel.objects.get(pk=second["id"]).is_default)

    def test_rename_archive_and_restore_keep_ledger_reference(self) -> None:
        """改名不改变渠道 ID，归档后流水仍能显示，恢复后不会抢走已有默认。"""
        first = self.create_channel("支付宝")
        second = self.create_channel("天天基金")
        order = Transaction.objects.create(
            user=self.user,
            channel_id=first["id"],
            asset=Asset.objects.create(code="A", name="测试基金", type="mix"),
            type="buy",
            venue="otc",
            trade_date=dt.date(2026, 12, 1),
            amount=Decimal("100"),
        )
        renamed = self.patch_channel(first["id"], {"name": "支付宝基金"})
        self.assertEqual(renamed.json(), {**first, "name": "支付宝基金", "is_used": True})
        self.assertEqual(self.patch_channel(first["id"], {"name": " "}).status_code, 400)
        self.assertEqual(self.patch_channel(second["id"], {"is_default": True}).status_code, 200)
        archived = self.patch_channel(first["id"], {"is_archived": True})
        self.assertTrue(archived.json()["is_archived"])
        active = self.client.get(self.list_url, {"include_archived": "0"}).json()["results"]
        self.assertEqual(active, [{**second, "is_default": True}])
        history = self.client.get(reverse("transactions:list")).json()["results"]
        self.assertEqual(len(history), 1)
        self.assertEqual(history[0]["id"], order.id)
        self.assertEqual(history[0]["channel_id"], first["id"])
        self.assertEqual(history[0]["channel_name"], "支付宝基金")
        restored = self.patch_channel(first["id"], {"is_archived": False})
        self.assertEqual(restored.json(), {**renamed.json(), "is_default": False})
        self.assertTrue(UserChannel.objects.get(pk=second["id"]).is_default)

    def test_channel_patch_cannot_modify_another_book(self) -> None:
        """拒绝跨账本改名、设默认和归档，两个账本的默认渠道都保持不变。"""
        first = self.create_channel("支付宝")
        other = User.objects.create_user("other", email="other@example.com")
        outside = UserChannel.objects.create(
            user=other, name="支付宝", type="bank", is_default=True
        )
        for change in ({"name": "其他"}, {"is_default": True}, {"is_archived": True}):
            self.assertEqual(self.patch_channel(outside.pk, change).status_code, 404)
        outside.refresh_from_db()
        self.assertEqual(outside.name, "支付宝")
        self.assertFalse(outside.is_archived)
        self.assertTrue(outside.is_default)
        self.assertTrue(UserChannel.objects.get(pk=first["id"]).is_default)

    def test_archive_via_patch(self) -> None:
        """归档可以通过 PATCH 切换。"""
        channel = self.create_channel("支付宝")

        response = self.patch_channel(channel["id"], {"is_archived": True})

        self.assertEqual(response.status_code, 200, response.content)
        self.assertTrue(UserChannel.objects.get(pk=channel["id"]).is_archived)

    def test_archiving_default_reassigns(self) -> None:
        """归档默认渠道时，默认顺延给创建时间最早的非归档渠道。"""
        first = self.create_channel("支付宝")
        second = self.create_channel("天天基金")

        response = self.patch_channel(first["id"], {"is_archived": True})

        self.assertEqual(response.status_code, 200, response.content)
        self.assertFalse(response.json()["is_default"], "响应体也要反映顺延结果")
        archived = UserChannel.objects.get(pk=first["id"])
        self.assertTrue(archived.is_archived)
        self.assertFalse(archived.is_default)
        self.assertTrue(UserChannel.objects.get(pk=second["id"]).is_default)

    def test_archiving_last_channel_leaves_no_default(self) -> None:
        """只剩归档渠道时没有默认；取消归档后重新成为默认。"""
        channel = self.create_channel("支付宝")

        self.patch_channel(channel["id"], {"is_archived": True})
        archived = UserChannel.objects.get(pk=channel["id"])
        self.assertFalse(archived.is_default)

        response = self.patch_channel(channel["id"], {"is_archived": False})

        self.assertEqual(response.status_code, 200, response.content)
        self.assertTrue(response.json()["is_default"], "取消归档后响应体应立即变成默认")
        self.assertTrue(UserChannel.objects.get(pk=channel["id"]).is_default)

    def test_cannot_set_archived_channel_as_default(self) -> None:
        """已归档的渠道不能设为默认，旧默认保持不变。"""
        first = self.create_channel("支付宝")
        second = self.create_channel("天天基金")
        self.patch_channel(second["id"], {"is_archived": True})

        response = self.patch_channel(second["id"], {"is_default": True})

        self.assertEqual(response.status_code, 400)
        self.assertIn("已归档", response.json()["is_default"][0])
        self.assertTrue(UserChannel.objects.get(pk=first["id"]).is_default)

    def test_cannot_unset_default_directly(self) -> None:
        """默认渠道不能直接取消，避免出现没有默认渠道的状态。"""
        first = self.create_channel("支付宝")

        response = self.patch_channel(first["id"], {"is_default": False})

        self.assertEqual(response.status_code, 400)
        self.assertIn("其他渠道", response.json()["is_default"][0])
        self.assertTrue(UserChannel.objects.get(pk=first["id"]).is_default)

    def test_delete_referenced_channel_returns_409(self) -> None:
        """有交易引用的渠道不能删除，返回 409。"""
        channel = self.create_channel("支付宝")
        asset = Asset.objects.create(
            code="000001", name="测试基金", type="mix", currency="CNY", market="CN"
        )
        Transaction.objects.create(
            user=self.user,
            asset=asset,
            channel=UserChannel.objects.get(pk=channel["id"]),
            type=Transaction.Type.BUY,
            venue=Transaction.Venue.OTC,
            trade_date=dt.date(2026, 12, 1),
            amount=Decimal("100"),
            shares=Decimal("10"),
        )

        response = self.client.delete(self.detail_url(channel["id"]))

        self.assertEqual(response.status_code, 409)
        self.assertIn("只能归档", response.json()["detail"])

    def test_channel_usage_is_read_only_and_includes_all_history(self) -> None:
        """同名渠道按 ID 检查引用，作废交易和已结束计划仍保留引用。"""
        asset = Asset.objects.create(code="REF", type="index")
        original = self.create_channel("银行")
        self.assertFalse(original["is_used"])
        Transaction.objects.create(
            user=self.user,
            channel_id=original["id"],
            asset=asset,
            type="buy",
            venue="otc",
            trade_date=dt.date(2026, 1, 5),
            amount=100,
            status="voided",
        )
        used = [original["id"]]
        for plan_status in ("active", "paused", "ended"):
            channel = self.create_channel("银行")
            SIPPlan.objects.create(
                user=self.user,
                channel_id=channel["id"],
                asset=asset,
                amount=100,
                frequency="daily",
                start_date=dt.date(2026, 1, 5),
                status=plan_status,
            )
            used.append(channel["id"])
        empty = self.create_channel("银行")
        patched = self.patch_channel(used[-1], {"is_archived": True, "is_used": False})
        self.assertTrue(patched.json()["is_used"])
        # Session、用户、分页总数和带两个 EXISTS 的列表查询，与行数无关。
        with self.assertNumQueries(4):
            rows = self.client.get(self.list_url).json()["results"]
        self.assertEqual([row["id"] for row in rows if row["is_used"]], used)
        for channel_id in used:
            url = self.detail_url(channel_id)
            self.assertTrue(self.client.get(url).json()["is_used"])
            rejected = self.client.delete(url)
            self.assertEqual(rejected.status_code, 409)
            self.assertIn("只能归档", rejected.json()["detail"])
        self.assertEqual(self.client.delete(self.detail_url(empty["id"])).status_code, 204)
        self.assertTrue(UserChannel.objects.get(pk=original["id"]).is_default)

    def test_channel_delete_checks_owner_and_skips_archived_when_promoting(self) -> None:
        """删除限本账本，顺延跳过归档项，创建时间相同时按 ID 选取。"""
        first = self.create_channel("默认")
        archived = self.create_channel("归档")
        self.patch_channel(archived["id"], {"is_archived": True})
        earlier = self.create_channel("Z")
        later = self.create_channel("A")
        created = UserChannel.objects.get(pk=earlier["id"]).created_at
        UserChannel.objects.filter(pk=later["id"]).update(created_at=created)
        url = self.detail_url(first["id"])
        self.client.logout()
        self.assertEqual(self.client.delete(url).status_code, 403)
        other = User.objects.create_user("other", email="other@example.com")
        open_page(self.client, other)
        outside = self.create_channel("默认")
        self.assertEqual(self.client.delete(url).status_code, 404)
        open_page(self.client, self.user)
        self.assertEqual(self.client.delete(url).status_code, 204)
        self.assertEqual(self.client.delete(url).status_code, 404)
        rows = self.client.get(self.list_url).json()["results"]
        self.assertEqual(rows[0], {**earlier, "is_default": True})
        self.assertTrue(UserChannel.objects.get(pk=outside["id"]).is_default)
        self.assertEqual(self.client.delete(self.detail_url(archived["id"])).status_code, 204)
        self.assertTrue(UserChannel.objects.get(pk=earlier["id"]).is_default)

    def test_delete_default_channel_reassigns(self) -> None:
        """删除默认渠道后，默认顺延给最早的非归档渠道。"""
        first = self.create_channel("支付宝")
        second = self.create_channel("天天基金")

        response = self.client.delete(self.detail_url(first["id"]))

        self.assertEqual(response.status_code, 204)
        self.assertTrue(UserChannel.objects.get(pk=second["id"]).is_default)
