"""持仓重放与分组估值。"""

import datetime as dt
from decimal import Decimal
from typing import Any
from unittest.mock import patch
from uuid import uuid4

from django.contrib.auth.models import User
from django.test import TestCase

from channels.models import UserChannel
from market_data.models import Asset, AssetPrice, FxRate
from portfolio.domain.position import calculate_positions
from transactions.models import Transaction
from transactions.tests.factories import create_entry


class PositionReplayTests(TestCase):
    """持仓计算：覆盖所有交易类型与边界条件。"""

    user: User
    cn_asset: Asset
    us_asset: Asset
    channel: UserChannel
    venue_otc: str
    venue_exchange: str

    @classmethod
    def setUpTestData(cls) -> None:
        """创建共享的用户、资产、渠道与价格/汇率数据。"""
        cls.user = User.objects.create_user(
            "holder", email="holder@example.com", password="pw-123456"
        )
        cls.cn_asset = Asset.objects.create(
            code="000001", name="测试基金", type="mix", currency="CNY", market="CN"
        )
        cls.us_asset = Asset.objects.create(
            code="SP500", name="标普500", type="index", currency="USD", market="US"
        )
        cls.channel = UserChannel.objects.create(
            user=cls.user, name="支付宝", type="third_party", is_default=True
        )
        cls.venue_otc = Transaction.Venue.OTC
        cls.venue_exchange = Transaction.Venue.EXCHANGE

    def setUp(self) -> None:
        """Value the fixture at its stated date, independently of the system clock."""
        self.enterContext(
            patch(
                "portfolio.domain.position.timezone.localdate", return_value=dt.date(2026, 12, 10)
            )
        )

    # -- helpers --

    def _tx(self, **overrides: Any) -> Transaction:
        """创建一个已确认交易，默认值全部提供。"""
        defaults: dict[str, Any] = {
            "user": self.user,
            "asset": self.cn_asset,
            "channel": self.channel,
            "type": Transaction.Type.BUY,
            "venue": self.venue_otc,
            "trade_date": dt.date(2026, 12, 1),
            "amount": Decimal("1000.00"),
            "fx_rate": Decimal("1.0"),
            "shares": Decimal("100.0000"),
            "fee": Decimal("0.00"),
            "status": Transaction.Status.CONFIRMED,
        }
        defaults.update(overrides)
        return create_entry(**defaults)

    def _price(
        self, asset: Asset, kind: str, price: str, date: dt.date | None = None
    ) -> AssetPrice:
        """创建一条价格记录。"""
        return AssetPrice.objects.create(
            asset=asset,
            kind=kind,
            price=Decimal(price),
            date=date or dt.date(2026, 12, 10),
        )

    def _fx(self, base: str, quote: str, rate: str) -> FxRate:
        """创建一条汇率记录。"""
        return FxRate.objects.create(
            base=base, quote=quote, rate=Decimal(rate), date=dt.date(2026, 12, 10)
        )

    # -- 基础买入 --

    def test_buy_creates_position(self) -> None:
        """单笔买入后，份额、成本、持仓天数正确。"""
        self._tx()
        self._price(self.cn_asset, "nav", "1.2000")

        rows, totals = calculate_positions(self.user)

        self.assertEqual(len(rows), 1)
        r = rows[0]
        self.assertEqual(r.shares, Decimal("100.0000"))
        self.assertEqual(r.remaining_cost, Decimal("1000.00"))
        self.assertEqual(r.cost_per_share, Decimal("10.0000"))
        self.assertEqual(r.market_value, Decimal("120.00"))
        self.assertEqual(r.holding_gain, Decimal("-880.00"))  # 市值 120 - 成本 1000
        self.assertIsNotNone(r.holding_gain_pct)
        self.assertGreater(r.holding_days, 0)

    # -- 卖出（加权平均成本） --

    def test_sell_reduces_by_weighted_average(self) -> None:
        """两次买入不同价位后卖出部分，按加权平均减少成本。"""
        self._tx(trade_date=dt.date(2026, 12, 1), amount=Decimal("1000"), shares=Decimal("100"))
        self._tx(trade_date=dt.date(2026, 12, 2), amount=Decimal("2000"), shares=Decimal("100"))
        # 加权均价 = (1000+2000)/200 = 15
        self._tx(
            type=Transaction.Type.SELL,
            trade_date=dt.date(2026, 12, 3),
            amount=Decimal("1600"),
            shares=Decimal("80"),
            fx_rate=Decimal("1.0"),
        )
        self._price(self.cn_asset, "nav", "16.0000")

        rows, _ = calculate_positions(self.user)

        self.assertEqual(len(rows), 1)
        r = rows[0]
        # 剩余份额: 200 - 80 = 120
        self.assertEqual(r.shares, Decimal("120.0000"))
        # 剩余成本: 3000 * (120/200) = 1800
        self.assertEqual(r.remaining_cost, Decimal("1800.00"))
        # 市值: 120 * 16 = 1920
        self.assertEqual(r.market_value, Decimal("1920.00"))
        self.assertEqual(r.holding_gain, Decimal("120.00"))

    def test_sell_generates_realized_gain(self) -> None:
        """卖出时按加权平均价计算已实现收益。"""
        self._tx(amount=Decimal("1000"), shares=Decimal("100"))  # 成本均价 10
        self._tx(
            type=Transaction.Type.SELL,
            amount=Decimal("1200"),  # 卖出金额
            shares=Decimal("80"),
            fx_rate=Decimal("1.0"),
        )
        self._price(self.cn_asset, "nav", "1.0000")

        rows, _ = calculate_positions(self.user)

        r = rows[0]
        # 卖出成本 = 1000 * 80/100 = 800，已实现收益 = 1200 - 800 = 400
        self.assertEqual(r.realized_gain, Decimal("400.00"))

    def test_full_sell_returns_none(self) -> None:
        """全部卖出后返回 None（不含 include_zero）。"""
        self._tx(amount=Decimal("1000"), shares=Decimal("100"))
        self._tx(
            type=Transaction.Type.SELL,
            amount=Decimal("1200"),
            shares=Decimal("100"),
        )

        rows, totals = calculate_positions(self.user)

        self.assertEqual(len(rows), 0)
        self.assertEqual(totals.count, 0)

    # -- include_zero --

    def test_include_zero_returns_zero_share_row(self) -> None:
        """include_zero=True 时已清仓行保留已实现收益与费用。"""
        self._tx(amount=Decimal("1000"), shares=Decimal("100"), fee=Decimal("2.50"))
        self._tx(
            type=Transaction.Type.SELL,
            amount=Decimal("1200"),
            shares=Decimal("100"),
            fee=Decimal("3.00"),
        )
        self._price(self.cn_asset, "nav", "1.5000")

        rows, _ = calculate_positions(self.user, include_zero=True)

        self.assertEqual(len(rows), 1)
        r = rows[0]
        self.assertEqual(r.shares, Decimal("0.0000"))
        self.assertEqual(r.remaining_cost, Decimal("0.00"))
        self.assertEqual(r.market_value, Decimal("0.00"))
        self.assertEqual(r.holding_gain, Decimal("0.00"))
        self.assertEqual(r.fee_total, Decimal("5.50"))
        self.assertAlmostEqual(r.realized_gain, Decimal("197.00"), places=2)

    # -- 现金分红 --

    def test_cash_dividend_adds_to_realized_gain(self) -> None:
        """现金分红直接计入已实现收益。"""
        self._tx(amount=Decimal("1000"), shares=Decimal("100"))
        self._tx(
            type=Transaction.Type.CASH_DIVIDEND,
            amount=Decimal("50"),
            shares=Decimal("0"),
        )
        self._price(self.cn_asset, "nav", "1.0000")

        rows, _ = calculate_positions(self.user)

        self.assertEqual(rows[0].realized_gain, Decimal("50.00"))

    # -- 转入 / 转出 --

    def test_transfer_moves_cost_without_gain(self) -> None:
        """转移只在渠道间结转份额和成本，原有持仓按新总成本合并。"""
        other = UserChannel.objects.create(user=self.user, name="直销")
        self._tx(amount=Decimal("2000"), shares=Decimal("200"))
        self._tx(channel=other, amount=Decimal("750"), shares=Decimal("60"))
        pair = dict(transfer_group=uuid4(), amount=Decimal("800"))
        self._tx(type="transfer_out", shares=Decimal("-80"), **pair)
        self._tx(type="transfer_in", shares=Decimal("80"), channel=other, **pair)
        self._price(self.cn_asset, "nav", "10.0000")

        rows, totals = calculate_positions(self.user)
        self.assertEqual(
            {r.channel_id: (r.shares, r.remaining_cost, r.realized_gain) for r in rows},
            {self.channel.pk: (120, 1200, 0), other.pk: (140, 1550, 0)},
        )
        self.assertEqual(totals.invested_cost, 2750)

    # -- 份额调整 --

    def test_share_adjustment_positive(self) -> None:
        """拆分增加份额，总成本不变。"""
        self._tx(amount=Decimal("1000"), shares=Decimal("100"))
        self._tx(
            type=Transaction.Type.SHARE_ADJUSTMENT,
            amount=Decimal("0"),
            shares=Decimal("20"),
        )
        self._price(self.cn_asset, "nav", "10.0000")

        rows, _ = calculate_positions(self.user)

        r = rows[0]
        self.assertEqual(r.shares, Decimal("120.0000"))
        self.assertEqual(r.remaining_cost, Decimal("1000.00"))
        self.assertEqual(r.cost_per_share, Decimal("8.3333"))

    def test_share_adjustment_negative(self) -> None:
        """合并减少份额，总成本不变。"""
        self._tx(amount=Decimal("1000"), shares=Decimal("100"))
        self._tx(
            type=Transaction.Type.SHARE_ADJUSTMENT,
            amount=Decimal("0"),
            shares=Decimal("-20"),
        )
        self._price(self.cn_asset, "nav", "10.0000")

        rows, _ = calculate_positions(self.user)

        r = rows[0]
        self.assertEqual(r.shares, Decimal("80.0000"))
        self.assertEqual(r.remaining_cost, Decimal("1000.00"))
        self.assertEqual(r.cost_per_share, Decimal("12.5000"))

    # -- 缺价 --

    def test_missing_price_sets_nulls(self) -> None:
        """没有价格记录时，市值和持仓收益为 None。"""
        self._tx()

        rows, _ = calculate_positions(self.user)

        r = rows[0]
        self.assertIsNone(r.market_value)
        self.assertIsNone(r.holding_gain)
        self.assertIsNone(r.holding_gain_pct)
        self.assertIsNone(r.cumulative_gain_pct)

    def test_exchange_venue_uses_close_price(self) -> None:
        """场内交易取收盘价而非净值。"""
        self._tx(venue=self.venue_exchange)
        self._price(self.cn_asset, "close", "15.5000")
        self._price(self.cn_asset, "nav", "14.0000")  # 净值更低，不应被使用

        rows, _ = calculate_positions(self.user)

        self.assertEqual(rows[0].latest_price, Decimal("15.5000"))

    # -- 缺汇率 --

    def test_missing_fx_rate_sets_market_value_none(self) -> None:
        """外币资产无汇率时，市值应为 None。"""
        self._tx(asset=self.us_asset, amount=Decimal("100"), shares=Decimal("10"))
        self._price(self.us_asset, "nav", "50.0000")
        # 不创建 FxRate

        rows, totals = calculate_positions(self.user)

        self.assertIsNone(rows[0].market_value)
        self.assertEqual(totals.missing_fx, 1)

    def test_fx_rate_applied_to_market_value(self) -> None:
        """外币资产有汇率时，市值按汇率折算为 CNY。"""
        self._tx(asset=self.us_asset, amount=Decimal("100"), shares=Decimal("10"))
        self._price(self.us_asset, "nav", "50.0000")
        self._fx("USD", "CNY", "7.2000")

        rows, _ = calculate_positions(self.user)

        # 市值 = 10 * 50 * 7.2 = 3600
        self.assertEqual(rows[0].market_value, Decimal("3600.00"))

    # -- 累计收益率 --

    def test_cumulative_gain_pct_with_holding_gain_only(self) -> None:
        """纯持仓收益场景：无卖出、无分红。"""
        self._tx(amount=Decimal("1000"), shares=Decimal("100"))
        self._price(self.cn_asset, "nav", "12.0000")

        rows, _ = calculate_positions(self.user)

        r = rows[0]
        # holding_gain = 1200 - 1000 = 200, realized=0, cost_of_sold=0
        # cumulative = (200 + 0 - 0) / (1000 + 0) * 100 = 20%
        cumulative = r.cumulative_gain_pct
        assert cumulative is not None
        self.assertAlmostEqual(cumulative, Decimal("20.00"), places=2)

    def test_cumulative_gain_pct_with_sell(self) -> None:
        """卖出后累计收益率合并已实现与未实现收益。"""
        self._tx(amount=Decimal("1000"), shares=Decimal("100"))
        self._tx(
            type=Transaction.Type.SELL,
            amount=Decimal("600"),
            shares=Decimal("50"),
        )
        self._price(self.cn_asset, "nav", "11.0000")

        rows, _ = calculate_positions(self.user)

        r = rows[0]
        # 剩余: 50 股, cost=500, mv=550, holding_gain=50
        # realized_gain = 600 - 500 = 100
        # cumulative = (50 + 100) / (500 + 500) * 100 = 15%
        cumulative = r.cumulative_gain_pct
        assert cumulative is not None
        self.assertAlmostEqual(cumulative, Decimal("15.00"), places=2)

    def test_cumulative_gain_pct_includes_dividend(self) -> None:
        """分红计入累计收益率分子。"""
        self._tx(amount=Decimal("1000"), shares=Decimal("100"))
        self._tx(
            type=Transaction.Type.CASH_DIVIDEND,
            amount=Decimal("50"),
            shares=Decimal("0"),
        )
        self._price(self.cn_asset, "nav", "10.0000")

        rows, _ = calculate_positions(self.user)

        r = rows[0]
        # holding_gain = 1000 - 1000 = 0, realized=50
        # cumulative = (0 + 50) / 1000 * 100 = 5%
        cumulative = r.cumulative_gain_pct
        assert cumulative is not None
        self.assertAlmostEqual(cumulative, Decimal("5.00"), places=2)

    def test_cumulative_gain_pct_zero_share_row(self) -> None:
        """已清仓行的累计收益率基于已实现收益与已卖出成本。"""
        self._tx(amount=Decimal("1000"), shares=Decimal("100"))
        self._tx(
            type=Transaction.Type.SELL,
            amount=Decimal("1200"),
            shares=Decimal("100"),
        )
        self._price(self.cn_asset, "nav", "1.0000")

        rows, _ = calculate_positions(self.user, include_zero=True)

        r = rows[0]
        # 已实现 = 1200 - 1000 = 200, cost_of_sold = 1000, holding=0
        # cumulative = (0 + 200) / (0 + 1000) * 100 = 20%
        cumulative = r.cumulative_gain_pct
        assert cumulative is not None
        self.assertAlmostEqual(cumulative, Decimal("20.00"), places=2)

    # -- 初始持仓的已实现收益扣除 --

    def test_opening_balance_realized_gain_deducted(self) -> None:
        """opening_balance 携带的历史已实现收益应从累计收益率分子扣除。"""
        self._tx(
            type=Transaction.Type.OPENING_BALANCE,
            amount=Decimal("1000"),
            shares=Decimal("100"),
            realized_gain=Decimal("200"),  # 历史已实现
        )
        self._tx(
            type=Transaction.Type.CASH_DIVIDEND,
            amount=Decimal("50"),
            shares=Decimal("0"),
        )
        self._price(self.cn_asset, "nav", "10.0000")

        rows, _ = calculate_positions(self.user)

        r = rows[0]
        self.assertEqual(r.realized_gain, Decimal("250.00"))
        self.assertEqual(r.cumulative_gain_pct, Decimal("5.00"))

    # -- 多 bucket --

    def test_multiple_buckets_by_venue(self) -> None:
        """同一资产不同场所分成不同持仓行。"""
        self._tx(venue=self.venue_otc, amount=Decimal("500"), shares=Decimal("50"))
        self._tx(venue=self.venue_exchange, amount=Decimal("500"), shares=Decimal("50"))
        self._price(self.cn_asset, "nav", "10.0000")
        self._price(self.cn_asset, "close", "10.0000")

        rows, _ = calculate_positions(self.user)

        self.assertEqual(len(rows), 2)

    # -- 费用 --

    def test_fee_accumulated_across_transactions(self) -> None:
        """费用在交易中累加。"""
        self._tx(fee=Decimal("2.00"))
        self._tx(fee=Decimal("3.50"))
        self._price(self.cn_asset, "nav", "1.0000")

        rows, _ = calculate_positions(self.user)

        self.assertEqual(rows[0].fee_total, Decimal("5.50"))

    # -- 权重 --

    def test_weight_sum_is_100(self) -> None:
        """两条持仓的权重之和应为 100。"""
        asset2 = Asset.objects.create(
            code="000002", name="基金二", type="bond", currency="CNY", market="CN"
        )
        self._tx(amount=Decimal("600"), shares=Decimal("60"))
        self._tx(asset=asset2, amount=Decimal("400"), shares=Decimal("40"))
        self._price(self.cn_asset, "nav", "10.0000")
        self._price(asset2, "nav", "10.0000")

        rows, _ = calculate_positions(self.user)

        self.assertAlmostEqual(rows[0].weight or Decimal("0"), Decimal("60.00"), places=2)
        self.assertAlmostEqual(rows[1].weight or Decimal("0"), Decimal("40.00"), places=2)

    # -- totals --

    def test_totals_aggregate_all_rows(self) -> None:
        """全量合计汇总所有行的市值、成本与收益。"""
        asset2 = Asset.objects.create(
            code="000003", name="基金三", type="index", currency="CNY", market="CN"
        )
        self._tx(amount=Decimal("600"), shares=Decimal("60"))
        self._tx(asset=asset2, amount=Decimal("400"), shares=Decimal("40"))
        self._price(self.cn_asset, "nav", "11.0000")
        self._price(asset2, "nav", "9.0000")

        rows, totals = calculate_positions(self.user)

        self.assertEqual(totals.count, 2)
        self.assertEqual(totals.market_value, Decimal("660.00") + Decimal("360.00"))
        self.assertEqual(totals.remaining_cost, Decimal("600.00") + Decimal("400.00"))

    # -- 空用户 / as-of / 已实现收益不重复 --

    def test_empty_user_returns_zero_totals(self) -> None:
        """没有任何已确认交易时返回空列表与全零合计（不能抛 TypeError）。"""
        empty = User.objects.create_user(
            "empty-one", email="empty@example.com", password="pw-123456"
        )

        rows, totals = calculate_positions(empty)

        self.assertEqual(rows, [])
        self.assertEqual(totals.count, 0)
        self.assertEqual(totals.market_value, Decimal("0.00"))
        self.assertEqual(totals.realized_gain, Decimal("0.00"))
        self.assertEqual(totals.missing_price, 0)

    def test_as_of_excludes_later_trades_and_prices(self) -> None:
        """as-of 语义：结算日之后的交易与价格不参与计算。"""
        self._tx(trade_date=dt.date(2026, 12, 5))
        self._tx(
            trade_date=dt.date(2026, 12, 20),
            amount=Decimal("500"),
            shares=Decimal("50"),
        )
        self._price(self.cn_asset, "nav", "10.0000", date=dt.date(2026, 12, 8))
        self._price(self.cn_asset, "nav", "20.0000", date=dt.date(2026, 12, 21))

        rows, totals = calculate_positions(self.user, dt.date(2026, 12, 10))

        self.assertEqual(len(rows), 1)
        # 只看到 12-05 的 100 份 × 12-08 的 10 元
        self.assertEqual(totals.market_value, Decimal("1000.00"))

    def test_realized_gain_not_double_counted_across_channels(self) -> None:
        """跨渠道归集不能让 totals.realized_gain 重复计算同一笔收益。"""
        channel2 = UserChannel.objects.create(user=self.user, name="天天基金", type="third_party")
        # 渠道 A：买入后全部卖出，产生 100 已实现收益
        self._tx(amount=Decimal("1000"), shares=Decimal("100"))
        self._tx(
            type=Transaction.Type.SELL,
            trade_date=dt.date(2026, 12, 2),
            amount=Decimal("1100"),
            shares=Decimal("100"),
        )
        # 渠道 B：同资产仍有持仓
        self._tx(
            channel=channel2,
            trade_date=dt.date(2026, 12, 3),
            amount=Decimal("500"),
            shares=Decimal("50"),
        )
        self._price(self.cn_asset, "nav", "10.0000")

        _, totals_live = calculate_positions(self.user, include_zero=False)
        _, totals_all = calculate_positions(self.user, include_zero=True)

        # 两种模式看到的已实现收益必须一致，且等于真实值 100
        self.assertEqual(totals_live.realized_gain, Decimal("100.00"))
        self.assertEqual(totals_all.realized_gain, Decimal("100.00"))
