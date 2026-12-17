"""演示数据必须是完整的交易，普通重跑和重置都只能操作自己的流水。"""

from datetime import date
from decimal import Decimal
from io import StringIO

from django.contrib.auth.models import User
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TestCase

from channels.models import UserChannel
from market_data.models import Asset, AssetPrice
from sips.models import SIPPlan
from snapshots.models import SnapshotRebuild
from transactions.models import RedemptionReceipt, Transaction


class DemoDataTests(TestCase):
    """同一基金下先存在真实账本数据。"""

    def setUp(self) -> None:
        """准备一个真实渠道和与演示数据同日的净值。"""
        self.user = User.objects.create_user("demo", email="demo@example.test")
        self.channel = UserChannel.objects.create(user=self.user, name="南方基金", type="direct")
        self.asset = Asset.objects.create(code="021000", type="qdii", name="已维护名称")
        self.price = AssetPrice.objects.create(
            asset=self.asset,
            kind="nav",
            date=date(2026, 12, 10),
            price=Decimal("2.1000"),
        )

    def seed(self, *, reset: bool = False) -> None:
        """在隔离的测试账号中运行演示命令。"""
        call_command(
            "seed_demo_holdings", username=self.user.username, reset=reset, stdout=StringIO()
        )

    def test_repeated_seeding_and_reset_preserve_real_debits(self) -> None:
        """保留真实的定投计划和实扣关联，演示赎回只有一张足额回单。"""
        plan = SIPPlan.objects.create(
            user=self.user,
            asset=self.asset,
            channel=self.channel,
            amount=200,
            frequency="daily",
            start_date=date(2026, 12, 10),
        )
        real = Transaction.objects.create(
            user=self.user,
            asset=self.asset,
            channel=self.channel,
            type="buy",
            source="sip",
            sip_plan=plan,
            venue="otc",
            trade_date=plan.start_date,
            amount=200,
        )
        self.seed()
        first_ids = set(Transaction.objects.values_list("pk", flat=True))
        pending = SnapshotRebuild.objects.get(user=self.user)
        self.seed()
        self.assertEqual(set(Transaction.objects.values_list("pk", flat=True)), first_ids)
        self.assertEqual(SnapshotRebuild.objects.get().updated_at, pending.updated_at)
        self.seed(reset=True)
        self.assertEqual(SnapshotRebuild.objects.get().user, self.user)
        real.refresh_from_db()
        self.assertEqual((real.sip_plan_id, real.status, real.amount), (plan.pk, "pending", 200))
        self.assertEqual(Transaction.objects.count(), len(first_ids))
        self.assertEqual(Transaction.objects.filter(pk__in=first_ids).get(), real)
        fill = RedemptionReceipt.objects.select_related("transaction").get()
        sale = fill.transaction
        self.assertEqual(
            (sale.type, sale.status, fill.remainder), ("sell", "confirmed", "complete")
        )
        self.assertEqual(
            (sale.shares, sale.net_proceeds, sale.confirm_date),
            (fill.shares, fill.net_proceeds, fill.confirm_date),
        )
        self.asset.refresh_from_db()
        self.price.refresh_from_db()
        self.assertEqual((self.asset.name, self.price.price), ("已维护名称", Decimal("2.1000")))

    def test_existing_opening_blocks_seed_and_reset(self) -> None:
        """同渠道有真实初始持仓时整次命令回滚。"""
        opening = Transaction.objects.create(
            user=self.user,
            asset=self.asset,
            channel=self.channel,
            type="opening_balance",
            venue="otc",
            trade_date=date(2026, 10, 1),
            status="confirmed",
            amount=99,
            shares=1,
        )
        for reset in (False, True):
            with self.assertRaisesMessage(CommandError, "已有初始持仓"):
                self.seed(reset=reset)
            self.assertEqual(Transaction.objects.get(), opening)
            opening.refresh_from_db()
            self.assertEqual((opening.amount, opening.shares), (99, 1))
