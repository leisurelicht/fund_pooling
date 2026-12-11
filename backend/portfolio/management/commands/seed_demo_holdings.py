"""插入三只纳斯达克 100 QDII 基金的演示持仓数据。

数据来源：三张基金 App 的资产详情截图（2026-12-11 采集）。截图上的份额、最新
净值与持仓成本被当作原始事实，市值 / 收益 / 收益率由持仓重放自动算出。

用法：
    python manage.py seed_demo_holdings                  # 默认写入 Licht 账号
    python manage.py seed_demo_holdings --username testuser
    python manage.py seed_demo_holdings --reset           # 先清空这三只基金再写入

口径说明（与 App 资产详情页对齐）：
- 三只基金均为场外（otc）人民币份额，净值取 nav，因此持仓重放会用 ``nav`` 计价。
- 三只基金分别从各自基金公司的**直销渠道**买入，每只基金一个渠道。
- App 上的「持仓成本」「基金资产 / 持仓金额」是**已确认 + 在途**的合计，本系统把
  两者分开：``opening_balance`` 记已确认持仓，``status=pending`` 的买入记在途资金。
  差额正好等于截图里各笔「交易确认中」定投的金额之和：
    * 021000：已确认成本 6200 + 在途 2×200 = 6600（App 持仓成本）；
      已确认市值 6079.89 + 400 = 6479.89（App 基金资产）；收益 -120.11，-1.94%。
    * 019441：已确认市值 3110.62 + 在途 (100 + 5) = 3215.62（App 总资产）；
      收益 -74.36，与截图一致。
    * 000834：已确认市值 2264.07 + 在途 2×50 = 2364.07（App 持仓金额）。
- 万家纳斯达克 100 的代码为 019441（万家纳斯达克100指数发起式（QDII）A 类）。
- 只有收益率一处仍有出入：019441 截图是 -2.41%，按已确认成本 3184.98 算为 -2.33%
  （差 0.08 个百分点），其余金额全部吻合。
"""

from __future__ import annotations

import datetime as dt
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError, CommandParser
from django.db import models
from django.db.models import F
from django.utils import timezone

from portfolio.domain.position import calculate_positions
from portfolio.models import Asset, AssetPrice, Channel, DailySnapshot, Transaction


@dataclass(frozen=True)
class DemoFund:
    """一只演示基金的静态事实。

    字段口径与基金 App 的资产详情页一致：

    - ``cost``：**已确认**部分的持仓成本，作为 opening_balance 的 amount。
    - ``pending_amounts``：已提交但仍在确认中的定投金额，每笔一个元素，会写成
      ``status=pending`` 的买入交易，不计入持仓，只体现在「在途资金」里。
    - ``shares`` / ``nav``：已确认份额与最新净值，市值由二者相乘得出。
    - ``legacy_*``：若该基金历史上曾托管转出 / 换渠道，填写源渠道的买入与
      卖出信息。系统会在源渠道写一笔 opening_balance + 一笔 sell，sell 产生
      的已实现收益通过跨渠道归集进入当前持仓的累计收益率。

    App 页面上显示的「持仓成本」「基金资产」都是**已确认 + 在途**的合计，因此
    会比本系统的已确认持仓多出 ``sum(pending_amounts)``。
    """

    code: str
    name: str
    channel_name: str
    shares: Decimal
    nav: Decimal
    nav_date: dt.date
    cost: Decimal
    pending_amounts: tuple[Decimal, ...] = ()

    # 托管转出的源渠道（只在发生过跨渠道转移的基金上填写）
    legacy_channel: str | None = None
    legacy_shares: Decimal | None = None
    legacy_cost: Decimal | None = None
    legacy_sell_nav: Decimal | None = None
    legacy_sell_date: dt.date | None = None


# 建仓日：早于所有净值日期，保证 holding_days 为正
OPENING_DATE = dt.date(2026, 6, 1)

DEMO_FUNDS: tuple[DemoFund, ...] = (
    DemoFund(
        code="021000",
        name="南方纳斯达克100指数发起（QDII）I",
        channel_name="南方基金",
        shares=Decimal("2933.32"),
        nav=Decimal("2.0727"),
        nav_date=dt.date(2026, 12, 10),
        cost=Decimal("6200.00"),
        # App 显示持仓成本 6600、基金资产 6479.89，比已确认部分各多 400
        pending_amounts=(Decimal("200.00"), Decimal("200.00")),
    ),
    DemoFund(
        code="019441",
        name="万家纳斯达克100指数发起式（QDII）A",
        channel_name="万家基金",
        shares=Decimal("2032.29"),
        nav=Decimal("1.5306"),
        nav_date=dt.date(2026, 12, 9),
        cost=Decimal("3184.98"),
        # App 显示总资产 3215.62，比已确认市值 3110.62 多 105（两笔定投 100 + 5）
        pending_amounts=(Decimal("100.00"), Decimal("5.00")),
        # 2026-11-12 蚂蚁基金 286.90 份托管转出，净值 1.6142 → 已实现 +21.88
        legacy_channel="蚂蚁基金",
        legacy_shares=Decimal("286.90"),
        legacy_cost=Decimal("441.23"),
        legacy_sell_nav=Decimal("1.6142"),
        legacy_sell_date=dt.date(2026, 11, 12),
    ),
    DemoFund(
        code="000834",
        name="大成纳斯达克100ETF联接（QDII）A",
        channel_name="大成基金",
        shares=Decimal("403.60"),
        nav=Decimal("5.6097"),
        nav_date=dt.date(2026, 12, 9),
        cost=Decimal("2300.00"),
        # App 显示持仓金额 2364.07，比已确认市值 2264.07 多 100（两笔各 50 的定投）
        pending_amounts=(Decimal("50.00"), Decimal("50.00")),
    ),
)


class Command(BaseCommand):
    """写入三只 QDII 基金的演示持仓，可重复执行。"""

    help = "插入三只纳斯达克100 QDII 基金作为测试持仓数据（幂等）"

    def add_arguments(self, parser: CommandParser) -> None:
        """配置目标用户与重置开关。"""
        parser.add_argument(
            "--username",
            default="Licht",
            help="数据写入哪个账号（默认 Licht）",
        )
        parser.add_argument(
            "--reset",
            action="store_true",
            help="先删除这三只基金在该账号下的交易记录，再重新写入",
        )

    def handle(self, *args: Any, **options: Any) -> None:
        """命令入口。"""
        username: str = options["username"]
        reset: bool = options["reset"]

        user_model = get_user_model()
        try:
            user = user_model.objects.get(username=username)
        except user_model.DoesNotExist as exc:
            raise CommandError(f"账号 {username!r} 不存在") from exc

        channels: list[Channel] = []

        if reset:
            codes = [f.code for f in DEMO_FUNDS]
            deleted, _ = Transaction.objects.filter(user=user, asset__code__in=codes).delete()
            self.stdout.write(self.style.WARNING(f"已删除 {deleted} 条相关交易记录"))

        for fund in DEMO_FUNDS:
            channel = self._ensure_channel(user, fund.channel_name)
            channels.append(channel)
            asset = self._upsert_asset(fund)
            self._upsert_price(asset, fund)

            self._upsert_opening_balance(user, asset, channel, fund)

            # 源渠道交易放在主渠道 opening_balance 之后：主渠道的 upsert 是
            # channel-agnostic 的，如果先写源渠道会导致主渠道覆盖掉它。
            if fund.legacy_channel is not None:
                legacy_ch = self._ensure_channel(user, fund.legacy_channel)
                self._upsert_legacy_sell(user, asset, legacy_ch, fund)
            self._upsert_pending_sips(user, asset, channel, fund)
            pending = sum(fund.pending_amounts, Decimal("0.00"))
            pending_note = f"  在途 {pending}" if pending > 0 else ""
            legacy_note = ""
            if fund.legacy_channel is not None and fund.legacy_shares is not None:
                legacy_note = f"  转出 {fund.legacy_shares} 份（{fund.legacy_channel}）"
            self.stdout.write(
                f"  {fund.code} {fund.name}  "
                f"{fund.shares} 份 @ {fund.nav}（{fund.nav_date}）  "
                f"成本 {fund.cost}{pending_note}{legacy_note}  渠道 {channel.name}"
            )

        self._upsert_snapshot(user, reset=reset)

        names = "、".join(dict.fromkeys(c.name for c in channels))
        self.stdout.write(
            self.style.SUCCESS(
                f"完成：{len(DEMO_FUNDS)} 只基金已写入账号 {user.username}，渠道 {names}"
            )
        )

    # -- 各实体写入 --------------------------------------------------------

    def _ensure_channel(self, user: Any, name: str) -> Channel:
        """按名称取一个直销渠道，没有则新建。

        三只基金各从自己的基金公司直销买入，因此每只基金一个渠道，``type``
        统一为 ``direct``。默认渠道只会在「当前没有可用默认渠道」时落到本次
        新建的渠道上；已有可用默认渠道时保持不动。
        """
        channel = Channel.objects.filter(user=user, name=name).first()
        if channel is not None:
            return channel

        has_active_default = Channel.objects.filter(
            user=user, is_default=True, is_archived=False
        ).exists()

        if has_active_default:
            make_default = False
        else:
            # 唯一约束只约束 is_default，不区分归档与否；归档渠道上的默认标记
            # 必须先清掉，否则新建默认渠道会撞 unique_default_channel_per_user。
            Channel.objects.filter(user=user, is_default=True).update(is_default=False)
            make_default = True

        return Channel.objects.create(
            user=user,
            name=name,
            type=Channel.Type.DIRECT,
            is_default=make_default,
        )

    def _upsert_asset(self, fund: DemoFund) -> Asset:
        """按基金代码写入资产。

        Asset 是全局字典，已有记录只补名称，不覆盖 status / is_listed 等
        可能由别处维护的元数据，避免把真实资产的「暂停申购 / 已清盘」改回正常。
        """
        asset, created = Asset.objects.get_or_create(
            code=fund.code,
            defaults={
                "name": fund.name,
                "type": Asset.Type.QDII,
                "currency": Asset.Currency.CNY,
                "market": Asset.Market.CN,
                "is_listed": False,
                "status": Asset.Status.NORMAL,
            },
        )
        if not created and asset.name != fund.name:
            asset.name = fund.name
            asset.save(update_fields=["name"])
        return asset

    def _upsert_price(self, asset: Asset, fund: DemoFund) -> None:
        """写入该基金指定日期的最新净值（手工来源）。"""
        AssetPrice.objects.update_or_create(
            asset=asset,
            date=fund.nav_date,
            kind=AssetPrice.Kind.NAV,
            defaults={"price": fund.nav, "source": AssetPrice.Source.MANUAL},
        )

    def _upsert_opening_balance(
        self, user: Any, asset: Asset, channel: Channel, fund: DemoFund
    ) -> None:
        """写入初始持仓交易，持仓重放据此得出份额与成本。

        查找键包含 ``channel``：同一资产可能在不同渠道各有历史 opening_balance
        （如托管转出的源渠道），必须按渠道区分，否则会把源渠道的交易删掉。
        """
        Transaction.objects.update_or_create(
            user=user,
            asset=asset,
            channel=channel,
            venue=Transaction.Venue.OTC,
            type=Transaction.Type.OPENING_BALANCE,
            status=Transaction.Status.CONFIRMED,
            defaults={
                "trade_date": OPENING_DATE,
                "amount": fund.cost,
                "shares": fund.shares,
                "nav": fund.nav,
                "fx_rate": Decimal("1.0"),
                "fee": Decimal("0.00"),
                "notes": "演示数据（来源：基金 App 资产详情截图）",
            },
        )

    def _upsert_legacy_sell(
        self, user: Any, asset: Asset, legacy_channel: Channel, fund: DemoFund
    ) -> None:
        """写入托管转出的源渠道交易：一笔 opening_balance + 一笔 sell。

        sell 的 amount 取 ``legacy_shares × legacy_sell_nav``，费用为零。
        持仓重放完后源渠道份额归零，其已实现收益会被跨渠道归集到主渠道的
        累计收益率中。
        """
        assert fund.legacy_shares is not None
        assert fund.legacy_sell_nav is not None
        assert fund.legacy_cost is not None
        assert fund.legacy_sell_date is not None

        sell_amount = (fund.legacy_shares * fund.legacy_sell_nav).quantize(Decimal("0.01"))

        # 1) opening_balance
        Transaction.objects.update_or_create(
            user=user,
            asset=asset,
            channel=legacy_channel,
            venue=Transaction.Venue.OTC,
            type=Transaction.Type.OPENING_BALANCE,
            status=Transaction.Status.CONFIRMED,
            defaults={
                "trade_date": OPENING_DATE,
                "amount": fund.legacy_cost,
                "shares": fund.legacy_shares,
                "nav": None,
                "fx_rate": Decimal("1.0"),
                "fee": Decimal("0.00"),
                "notes": "演示数据 — 源渠道初始买入（后续转出）",
            },
        )

        # 2) sell（幂等：同一天同金额的 sell 只留一条）
        existing_sell = Transaction.objects.filter(
            user=user,
            asset=asset,
            channel=legacy_channel,
            venue=Transaction.Venue.OTC,
            type=Transaction.Type.SELL,
            trade_date=fund.legacy_sell_date,
            status=Transaction.Status.CONFIRMED,
        ).first()

        if existing_sell is not None:
            existing_sell.amount = sell_amount
            existing_sell.shares = fund.legacy_shares
            existing_sell.nav = fund.legacy_sell_nav
            existing_sell.save()
        else:
            Transaction.objects.create(
                user=user,
                asset=asset,
                channel=legacy_channel,
                venue=Transaction.Venue.OTC,
                type=Transaction.Type.SELL,
                trade_date=fund.legacy_sell_date,
                amount=sell_amount,
                shares=fund.legacy_shares,
                nav=fund.legacy_sell_nav,
                fx_rate=Decimal("1.0"),
                fee=Decimal("0.00"),
                status=Transaction.Status.CONFIRMED,
                source=Transaction.Source.MANUAL,
                notes="演示数据 — 托管转出（按转出净值结算）",
            )

    def _upsert_pending_sips(
        self, user: Any, asset: Asset, channel: Channel, fund: DemoFund
    ) -> None:
        """写入「定投确认中」的在途买入，不参与持仓重放。

        这些交易的 ``status`` 为 pending，只体现在「在途资金」里，用来复现
        App 上「持仓成本 / 基金资产」比已确认持仓多出来的那部分金额。

        幂等做法：先删掉该资产名下的 pending 交易，再按 ``pending_amounts``
        重建，避免重复叠加。

        注意：这个删除在**每次运行**都会执行，不只 ``--reset``。三只基金都有
        ``pending_amounts``，所以重跑会用演示金额重建对应的待确认记录；等 05-sips
        落地、真实定投开始产生 pending 交易后，这会覆盖掉真实的待确认记录，
        届时需要给删除加限定（例如只删本次自己建的、带特定标记的行）。
        """
        Transaction.objects.filter(
            user=user, asset=asset, status=Transaction.Status.PENDING
        ).delete()

        if not fund.pending_amounts:
            return

        today = timezone.localdate()
        for amount in fund.pending_amounts:
            Transaction.objects.create(
                user=user,
                asset=asset,
                channel=channel,
                venue=Transaction.Venue.OTC,
                type=Transaction.Type.BUY,
                trade_date=today,
                amount=amount,
                fx_rate=Decimal("1.0"),
                # 份额要等确认后才确定，确认前记 0
                shares=Decimal("0.0000"),
                nav=fund.nav,
                fee=Decimal("0.00"),
                status=Transaction.Status.PENDING,
                source=Transaction.Source.SIP,
                notes="定投确认中（演示数据）",
            )

    def _upsert_snapshot(self, user: Any, *, reset: bool) -> None:
        """写入今日快照，让总览页的累计收益与持仓口径一致。

        总览的累计收益 / 成本基础读的是 ``DailySnapshot``，快照为空时会退化成
        0.00，与持仓页对不上。这里按重放结果补一条今日快照。

        已存在今日快照时默认跳过，避免覆盖真实结算结果；``--reset`` 只更新
        由持仓与在途推导出来的字段，保留 daily_gain / daily_gain_pct / net_inflow
        / daily_gain_reason 等由结算产生的字段，不整行删除。

        ``in_transit`` 由未确认交易聚合而来，重算只会让它与当前在途一致，
        因此也归入可重算字段。
        """
        today = timezone.localdate()

        # include_zero=True 才能把已清仓持仓的已实现收益一并计入
        rows, totals = calculate_positions(user, include_zero=True)
        realized_gain = sum((r.realized_gain for r in rows), Decimal("0.00"))

        # 在途口径见架构 §3.8：只算「钱已付、份额未确认」的买入，按交易日汇率折成 CNY
        pending_total = Transaction.objects.filter(
            user=user,
            status=Transaction.Status.PENDING,
            type=Transaction.Type.BUY,
        ).aggregate(total=models.Sum(F("amount") * F("fx_rate")))["total"]
        in_transit = (pending_total or Decimal("0.00")).quantize(Decimal("0.01"))

        position_fields = {
            "total_market_value": totals.market_value,
            "remaining_cost": totals.remaining_cost,
            "holding_gain": totals.holding_gain,
            "realized_gain": realized_gain,
            "in_transit": in_transit,
            "missing_price": totals.missing_price,
            "missing_fx": totals.missing_fx,
        }

        snapshot = DailySnapshot.objects.filter(user=user, date=today).first()

        if snapshot is None:
            has_previous = DailySnapshot.objects.filter(user=user, date__lt=today).exists()
            DailySnapshot.objects.create(
                user=user,
                date=today,
                # 简化口径：一期只把累计投入当作净流入，未按买卖日期区分，
                # 也不含 pending 的在途部分；等 daily_gain 真正开始计算时需要补齐
                net_inflow=totals.remaining_cost,
                daily_gain=None,
                daily_gain_pct=None,
                daily_gain_reason="" if has_previous else "缺少前一交易日的快照",
                **position_fields,
            )
            self.stdout.write(
                f"  已写入 {today} 的快照：收益 {totals.holding_gain}，"
                f"成本 {totals.remaining_cost}，在途 {in_transit}"
            )
            return

        if not reset:
            self.stdout.write(
                self.style.WARNING(f"已存在 {today} 的快照，跳过（加 --reset 可更新）")
            )
            return

        for field, value in position_fields.items():
            setattr(snapshot, field, value)
        snapshot.save(update_fields=list(position_fields))
        self.stdout.write(
            f"  已更新 {today} 快照的持仓字段："
            f"收益 {totals.holding_gain}，成本 {totals.remaining_cost}"
        )
