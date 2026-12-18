"""渠道跨入口写入保持默认渠道与用户归属。"""

from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

from django.contrib.auth.models import User
from django.db import connections
from django.test import TestCase, TransactionTestCase
from django.urls import reverse
from rest_framework.test import APIClient

from channels.models import Channel
from core.tests.clients import open_page


class ChannelWriteTests(TransactionTestCase):
    """不同数据库连接同时写入同一账本。"""

    def test_concurrent_first_channels(self) -> None:
        """空账本没有候选行可锁，用户锁仍保证两个新建请求都成功。"""
        owner = User.objects.create_user("concurrent", email="concurrent@example.test")
        start = Barrier(2)

        def create(name: str) -> int:
            try:
                client = APIClient()
                open_page(client, owner)
                start.wait(timeout=10)
                return client.post(
                    reverse("channels:channel-list"), {"name": name, "type": "bank"}
                ).status_code
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=2) as workers:
            self.assertEqual(list(workers.map(create, ["甲", "乙"])), [201, 201])
        self.assertEqual(owner.channels.count(), 2)
        self.assertEqual(owner.channels.get(is_default=True), owner.channels.earliest("pk"))

    def test_concurrent_preset_additions(self) -> None:
        """同时添加同一个预置平台时只写一次，另一个请求明确告知重复。"""
        owner = User.objects.create_user("subscriber", email="subscriber@example.test")
        preset = Channel.objects.create(name="并发测试", type="bank")
        start = Barrier(2)

        def add() -> int:
            try:
                client = APIClient()
                open_page(client, owner)
                start.wait(timeout=10)
                return client.post(
                    reverse("channels:channel-list"), {"preset_id": preset.pk}, format="json"
                ).status_code
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=2) as workers:
            requests = [workers.submit(add) for _ in range(2)]
            self.assertEqual(sorted(f.result() for f in requests), [201, 409])
        self.assertEqual(owner.channels.get().preset, preset)
        self.assertTrue(owner.channels.get().is_default)


class ChannelAdminTests(TestCase):
    """后台不能跨账本移动渠道，归档和删除后须补齐默认。"""

    def test_admin_preset_and_personal_alias(self) -> None:
        """平台改名后无别名的账本跟随更新，编辑别名不能改写绑定及所属用户。"""
        admin = User.objects.create_superuser("admin", email="admin@example.test")
        owner = User.objects.create_user("owner", email="owner@example.test")
        self.client.force_login(admin)
        response = self.client.post(
            reverse("admin:channels_channel_add"), {"name": "公共平台", "type": "bank"}
        )
        self.assertEqual(response.status_code, 302)
        preset = Channel.objects.get(name="公共平台")
        response = self.client.post(
            reverse("admin:channels_userchannel_add"), {"user": owner.pk, "preset": preset.pk}
        )
        self.assertEqual(response.status_code, 302)
        personal = owner.channels.get(is_default=True)
        response = self.client.post(
            reverse("admin:channels_channel_change", args=[preset.pk]),
            {"name": "新平台名", "type": "broker"},
        )
        self.assertEqual(response.status_code, 302)
        personal.refresh_from_db()
        self.assertEqual(personal.display_name, "新平台名")
        response = self.client.post(
            reverse("admin:channels_userchannel_change", args=[personal.pk]),
            {
                "name": "专属别名",
                "reviewed_version": personal.updated_at.isoformat(),
                "user": admin.pk,
                "preset": "",
                "type": "bank",
                "is_default": "on",
            },
        )
        self.assertEqual(response.status_code, 302)
        personal.refresh_from_db()
        self.assertEqual(personal.user, owner)
        self.assertEqual(personal.preset, preset)
        self.assertEqual(personal.display_type, "broker")
        self.assertEqual(personal.alias, "专属别名")
        preset.refresh_from_db()
        self.assertEqual(preset.name, "新平台名")

    def test_admin_writes(self) -> None:
        """覆盖新建、归档、批量删除与单条删除。"""
        owner = User.objects.create_superuser("admin", email="admin@example.test")
        other = User.objects.create_user("other", email="other@example.test")
        self.client.force_login(owner)
        data = {"name": "甲", "user": owner.pk, "type": "bank"}
        response = self.client.post(reverse("admin:channels_userchannel_add"), data)
        self.assertEqual(response.status_code, 302)
        first = owner.channels.get(is_default=True)
        second, third, fourth = [
            owner.channels.create(name=name, type="bank") for name in ["乙", "丙", "丁"]
        ]
        response = self.client.post(
            reverse("admin:channels_userchannel_change", args=[first.pk]),
            {
                **data,
                "user": other.pk,
                "is_archived": "on",
                "is_default": "on",
                "reviewed_version": first.updated_at.isoformat(),
            },
        )
        self.assertEqual(response.status_code, 302)
        self.assertEqual(owner.channels.get(is_archived=True), first)
        self.assertEqual(owner.channels.get(is_default=True), second)
        other_default = other.channels.create(name="甲", type="bank", is_default=True)
        other_backup = other.channels.create(name="乙", type="bank")
        self.client.post(
            reverse("admin:channels_userchannel_changelist"),
            {
                "action": "delete_selected",
                "_selected_action": [other_default.pk, second.pk],
                "post": "yes",
            },
        )
        self.assertFalse(owner.channels.filter(pk=second.pk).exists())
        self.assertEqual(owner.channels.get(is_default=True), third)
        self.assertFalse(other.channels.filter(pk=other_default.pk).exists())
        self.assertEqual(other.channels.get(is_default=True), other_backup)
        self.client.post(
            reverse("admin:channels_userchannel_delete", args=[third.pk]), {"post": "yes"}
        )
        self.assertFalse(owner.channels.filter(pk=third.pk).exists())
        self.assertEqual(owner.channels.get(is_default=True), fourth)
