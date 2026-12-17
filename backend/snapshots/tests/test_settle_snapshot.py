"""日结命令的估值、收益与幂等写入。"""

import datetime as dt
from decimal import Decimal
from typing import Any

from django.contrib.auth.models import User
from django.test import TestCase

from channels.models import UserChannel
from market_data.models import Asset, AssetPrice
from snapshots.management.commands.settle_snapshot import Command
from snapshots.models import DailySnapshot
from transactions.models import Transaction
from transactions.tests.factories import create_entry


class SettleSnapshotTests(TestCase):
    """``settle_snapshot`` 命令：快照落库、幂等与当日涨跌口径。"""

    user: User
    asset: Asset
    channel: UserChannel
    settle_date: dt.date

    @classmethod
    def setUpTestData(cls) -> None:
        """创建共享的用户、资产与渠道。"""
        cls.user = User.objects.create_user(
            "settler", email="settler@example.com", password="pw-123456"
        )
        cls.asset = Asset.objects.create(
            code="110020", name="结算基金", type="mix", currency="CNY", market="CN"
        )
        cls.channel = UserChannel.objects.create(
            user=cls.user, name="招商银行", type="bank", is_default=True
        )
        cls.settle_date = dt.date(2026, 12, 10)

    def _buy(self, *, day: dt.date, amount: str, shares: str, **kw: Any) -> Transaction:
        return create_entry(
            user=self.user,
            asset=self.asset,
            channel=self.channel,
            venue=Transaction.Venue.OTC,
            type=kw.pop("type", Transaction.Type.BUY),
            trade_date=day,
            amount=Decimal(amount),
            fx_rate=Decimal("1.0"),
            shares=Decimal(shares),
            fee=Decimal("0.00"),
            status=kw.pop("status", Transaction.Status.CONFIRMED),
            **kw,
        )

    def _price(self, price: str, day: dt.date) -> None:
        AssetPrice.objects.create(asset=self.asset, kind="nav", price=Decimal(price), date=day)

    def _settle(self, day: dt.date, *, force: bool = False) -> bool:
        return Command()._settle_user(self.user, day, force=force)

    def test_writes_snapshot_for_first_day(self) -> None:
        """无前序快照时照常落库，涨跌置空并写入原因。"""
        self._buy(day=dt.date(2026, 12, 9), amount="1000", shares="100")
        self._price("10.0000", dt.date(2026, 12, 9))

        Command()._settle_user(self.user, self.settle_date, force=False)

        snap = DailySnapshot.objects.get(user=self.user, date=self.settle_date)
        self.assertEqual(snap.total_market_value, Decimal("1000.00"))
        self.assertIsNone(snap.daily_gain)
        self.assertEqual(snap.daily_gain_reason, "缺少前一日快照")

    def test_daily_gain_uses_previous_snapshot(self) -> None:
        """有完整前序快照时算出当日涨跌，并扣掉当日净流入。"""
        self._buy(day=dt.date(2026, 12, 9), amount="1000", shares="100")
        self._price("10.0000", dt.date(2026, 12, 9))
        Command()._settle_user(self.user, dt.date(2026, 12, 9), force=False)

        # 次日价格涨到 11，无新买入
        self._price("11.0000", self.settle_date)
        Command()._settle_user(self.user, self.settle_date, force=False)

        snap = DailySnapshot.objects.get(user=self.user, date=self.settle_date)
        self.assertEqual(snap.total_market_value, Decimal("1100.00"))
        self.assertEqual(snap.daily_gain, Decimal("100.00"))
        self.assertIsNotNone(snap.daily_gain_pct)

    def test_purchase_does_not_look_like_gain(self) -> None:
        """当日买入的金额从涨跌里扣除，不能被当成收益。"""
        self._buy(day=dt.date(2026, 12, 9), amount="1000", shares="100")
        self._price("10.0000", dt.date(2026, 12, 9))
        Command()._settle_user(self.user, dt.date(2026, 12, 9), force=False)

        # 当日再买 500，价格不变
        self._buy(day=self.settle_date, amount="500", shares="50")
        self._price("10.0000", self.settle_date)
        Command()._settle_user(self.user, self.settle_date, force=False)

        snap = DailySnapshot.objects.get(user=self.user, date=self.settle_date)
        self.assertEqual(snap.net_inflow, Decimal("500.00"))
        self.assertEqual(snap.daily_gain, Decimal("0.00"))

    def test_skips_existing_snapshot_without_force(self) -> None:
        """重复执行不产生新行，也不改写已有值。"""
        self._buy(day=dt.date(2026, 12, 9), amount="1000", shares="100")
        self._price("10.0000", dt.date(2026, 12, 9))
        Command()._settle_user(self.user, self.settle_date, force=False)

        before = DailySnapshot.objects.get(user=self.user, date=self.settle_date)
        Command()._settle_user(self.user, self.settle_date, force=False)

        rows = DailySnapshot.objects.filter(user=self.user, date=self.settle_date)
        self.assertEqual(rows.count(), 1)
        self.assertEqual(rows.first().total_market_value, before.total_market_value)  # type: ignore[union-attr]

    def test_force_updates_in_place(self) -> None:
        """--force 就地更新，不新增行。"""
        self._buy(day=dt.date(2026, 12, 9), amount="1000", shares="100")
        self._price("10.0000", dt.date(2026, 12, 9))
        Command()._settle_user(self.user, self.settle_date, force=False)

        self._price("12.0000", self.settle_date)
        Command()._settle_user(self.user, self.settle_date, force=True)

        rows = DailySnapshot.objects.filter(user=self.user, date=self.settle_date)
        self.assertEqual(rows.count(), 1)
        self.assertEqual(rows.first().total_market_value, Decimal("1200.00"))  # type: ignore[union-attr]

    def test_missing_price_blocks_daily_gain(self) -> None:
        """当日缺价格时照常写快照，但涨跌置空并说明原因。"""
        self._buy(day=dt.date(2026, 12, 9), amount="1000", shares="100")
        # 故意不给价格
        Command()._settle_user(self.user, self.settle_date, force=False)

        snap = DailySnapshot.objects.get(user=self.user, date=self.settle_date)
        self.assertIsNone(snap.daily_gain)
        self.assertEqual(snap.missing_price, 1)
        self.assertEqual(snap.daily_gain_reason, "当日缺价格，涨跌无法计算")

    def test_incomplete_previous_snapshot_not_used_as_baseline(self) -> None:
        """前一日快照本身缺数据时，不能拿它做基准算涨跌。"""
        self._buy(day=dt.date(2026, 12, 8), amount="1000", shares="100")
        self._price("10.0000", dt.date(2026, 12, 9))
        DailySnapshot.objects.create(
            user=self.user,
            date=dt.date(2026, 12, 9),
            total_market_value=Decimal("0.00"),
            remaining_cost=Decimal("0.00"),
            holding_gain=Decimal("0.00"),
            realized_gain=Decimal("0.00"),
            in_transit=Decimal("0.00"),
            net_inflow=Decimal("0.00"),
            missing_price=1,
            missing_fx=0,
            daily_gain_reason="当日缺价格，涨跌无法计算",
        )

        Command()._settle_user(self.user, self.settle_date, force=False)

        snap = DailySnapshot.objects.get(user=self.user, date=self.settle_date)
        self.assertIsNone(snap.daily_gain)
        self.assertEqual(snap.daily_gain_reason, "前一日快照缺数据")

    def test_sell_enters_net_inflow_on_receipt_date(self) -> None:
        """场外赎回按实际回单日归属，申请当天不提前计回款。"""
        self._buy(day=dt.date(2026, 12, 9), amount="1000", shares="100")
        self._price("10.0000", dt.date(2026, 12, 9))
        Command()._settle_user(self.user, dt.date(2026, 12, 9), force=False)

        self._buy(
            day=dt.date(2026, 12, 9),
            amount="600",
            shares="50",
            type=Transaction.Type.SELL,
            confirm_date=self.settle_date,
        )
        Command()._settle_user(self.user, self.settle_date, force=False)

        snap = DailySnapshot.objects.get(user=self.user, date=self.settle_date)
        self.assertEqual(snap.net_inflow, Decimal("-600.00"))
