"""校验账本重放与不同页面的业务日期、用户和资产范围。"""

from datetime import date, datetime, timedelta
from decimal import Decimal
from unittest.mock import patch

from django.contrib.auth.models import User
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from channels.models import UserChannel
from core.tests.clients import open_page
from market_data.calendar import SHANGHAI
from market_data.models import Asset, AssetPrice
from snapshots.models import DailySnapshot
from transactions.domain.ledger import load_ledger
from transactions.models import Transaction


class PortfolioReadTests(TestCase):
    """持仓查询只读本人截至上海当天的交易和价格。"""

    day = date(2026, 11, 25)

    def setUp(self) -> None:
        """准备今天、明天和其他用户三种范围的数据。"""
        self.user = User.objects.create_user("reader", email="reader@example.test")
        other = User.objects.create_user("another", email="another@example.test")
        open_page(self.client, self.user)
        self.asset = Asset.objects.create(code="FOCUS", name="组合基金", type="index")
        other_asset = Asset.objects.create(code="OTHER", name="其他基金", type="index")
        tomorrow = self.day + timedelta(days=1)
        for account in (self.user, other):
            channel = UserChannel.objects.create(user=account, name="银行")
            for asset, day in (
                (self.asset, self.day),
                (other_asset, self.day),
                (self.asset, tomorrow),
            ):
                Transaction.objects.create(
                    user=account,
                    channel=channel,
                    asset=asset,
                    type="buy",
                    venue="otc",
                    trade_date=day,
                    confirm_date=day,
                    confirmed_amount=100,
                    amount=100,
                    shares=10,
                    status="confirmed",
                )
        for asset in (self.asset, other_asset):
            AssetPrice.objects.create(asset=asset, date=self.day, kind="nav", price=11)
            AssetPrice.objects.create(asset=asset, date=tomorrow, kind="nav", price=88)

    @timezone.override("Pacific/Kiritimati")
    def test_shared_day_and_replay_scope(self) -> None:
        """其他时区已跨日时，三个入口仍各自只读取一次本人的当日账本。"""
        instant = datetime(2026, 11, 25, 23, 59, tzinfo=SHANGHAI)
        self.enterContext(patch("django.utils.timezone.now", return_value=instant))
        with patch("portfolio.services.book.load_ledger", wraps=load_ledger) as replay:
            summary = self.client.get(reverse("portfolio:summary")).json()
            replay.assert_called_once_with(self.user, self.day, asset=None, share_relations=True)
            replay.reset_mock()
            page = self.client.get(reverse("portfolio:position-list"), {"page_size": 1}).json()
            replay.assert_called_once_with(self.user, self.day, asset=None, share_relations=True)
            replay.reset_mock()
            detail = self.client.get(
                reverse("portfolio:asset-detail", args=[self.asset.code])
            ).json()
            replay.assert_called_once_with(
                self.user, self.day, asset=self.asset, share_relations=True
            )
        self.assertEqual(summary["price_as_of"], str(self.day))
        self.assertEqual(summary["total_market_value"], "220.00")
        self.assertEqual(summary["total_market_value"], page["totals"]["market_value"])
        self.assertEqual((page["count"], len(page["results"])), (2, 1))
        self.assertEqual(page["results"][0]["asset_code"], self.asset.code)
        self.assertEqual(detail["totals"]["market_value"], "110.00")
        self.assertEqual(detail["totals"]["total_gain"], "10.00")
        self.assertEqual(page["results"][0]["market_value"], detail["holdings"][0]["market_value"])

    def test_large_live_amounts(self) -> None:
        """实时在途和当日涨跌可能超过单行快照精度，按分完整返回。"""
        instant = datetime(2026, 11, 25, 23, 59, tzinfo=SHANGHAI)
        self.enterContext(patch("django.utils.timezone.now", return_value=instant))
        channel = UserChannel.objects.get(user=self.user)
        Transaction.objects.create(
            user=self.user,
            asset=self.asset,
            channel=channel,
            type="buy",
            venue="otc",
            trade_date=self.day,
            amount=Decimal("1000000000000.01"),
            status="pending",
        )
        DailySnapshot.objects.create(
            user=self.user,
            date=self.day - timedelta(days=1),
            total_market_value=Decimal("0.01"),
            remaining_cost=0,
            holding_gain=0,
            realized_gain=0,
            in_transit=0,
            net_inflow=0,
        )
        Transaction.objects.filter(
            user=self.user, trade_date=self.day, status="confirmed", asset=self.asset
        ).update(shares=Decimal("100000000000"))
        summary = self.client.get(reverse("portfolio:summary")).json()
        self.assertEqual(summary["in_transit"], "1000000000000.01")
        self.assertEqual(summary["daily_gain"], "1099999999909.99")
        self.assertEqual(summary["daily_gain_pct"], "10999999999099900.0000")
