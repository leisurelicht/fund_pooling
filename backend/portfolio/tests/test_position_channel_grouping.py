"""按资产分组时渠道名的保留规则：单渠道保留名称，跨渠道合并后置空。"""

from datetime import date

from django.contrib.auth.models import User
from django.test import TestCase

from channels.models import UserChannel
from market_data.models import Asset, AssetPrice
from portfolio.domain.position import calculate_positions
from transactions.models import Transaction
from transactions.tests.factories import create_entry


class ChannelNameInAssetGrouping(TestCase):
    """单渠道保留渠道名；跨渠道合并后置 None。"""

    day = date(2026, 1, 9)

    def setUp(self) -> None:
        """建一个用户、一只资产、两个渠道与当日净值。"""
        self.user = User.objects.create_user("probe", email="probe@example.test")
        self.asset = Asset.objects.create(code="000222", name="探测基金")
        self.primary = UserChannel.objects.create(user=self.user, name="直销", type="direct")
        self.secondary = UserChannel.objects.create(user=self.user, name="银行", type="bank")
        AssetPrice.objects.create(asset=self.asset, kind="nav", date=self.day, price=10)

    def buy(self, channel: UserChannel, shares: int, amount: int) -> None:
        """写一笔已确认买入，成本按金额摊到份额上。"""
        Transaction.objects.create(
            user=self.user,
            asset=self.asset,
            type="buy",
            channel=channel,
            venue="otc",
            status="confirmed",
            trade_date=date(2026, 1, 5),
            confirm_date=date(2026, 1, 5),
            confirmed_amount=amount,
            amount=amount,
            shares=shares,
        )

    def test_single_channel_keeps_name(self) -> None:
        """只有一个渠道持仓时保留该渠道名称。"""
        self.buy(self.primary, 100, 1000)
        rows, _ = calculate_positions(self.user, self.day, group="asset")
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0].channel_name, "直销")

    def test_two_channels_yield_none(self) -> None:
        """两个渠道都有持仓时无法归属单一渠道，名称置空。"""
        self.buy(self.primary, 100, 1000)
        self.buy(self.secondary, 50, 500)
        rows, _ = calculate_positions(self.user, self.day, group="asset")
        self.assertEqual(len(rows), 1)
        self.assertIsNone(rows[0].channel_name)

    def test_closed_channel_does_not_count_as_multi_channel(self) -> None:
        """在一个渠道清仓后，仍持有的单渠道必须保留渠道名而不是判为多渠道。"""
        self.buy(self.primary, 100, 1000)
        self.buy(self.secondary, 50, 500)
        create_entry(
            user=self.user,
            asset=self.asset,
            type="sell",
            channel=self.secondary,
            venue="otc",
            status="confirmed",
            trade_date=date(2026, 1, 7),
            amount=500,
            shares=50,
            fee=0,
        )
        rows, _ = calculate_positions(self.user, self.day, group="asset", include_zero=True)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0].channel_name, "直销")
        self.assertEqual(rows[0].shares, 100)

    def test_channel_grouping_keeps_each_name(self) -> None:
        """按渠道分组时每行保留各自的渠道名。"""
        self.buy(self.primary, 100, 1000)
        self.buy(self.secondary, 50, 500)
        rows, _ = calculate_positions(self.user, self.day, group="channel")
        self.assertEqual(sorted(r.channel_name for r in rows), ["直销", "银行"])
