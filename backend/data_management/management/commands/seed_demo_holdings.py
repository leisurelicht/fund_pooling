"""插入三只纳斯达克 100 QDII 基金的演示持仓数据。

数据来源：三张基金 App 的资产详情截图（2026-12-11 采集）。截图上的份额、最新
净值与持仓成本被当作原始事实，市值 / 收益 / 收益率由持仓重放自动算出。

用法：
    python manage.py seed_demo_holdings --username testuser
    python manage.py seed_demo_holdings --username testuser --reset

普通重跑沿用已生成的流水。重置只重建本命令创建的交易并重新结算当天。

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
from uuid import NAMESPACE_URL, uuid5

from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError, CommandParser
from django.db import transaction
from django.utils import timezone

from accounts.locks import lock_users
from channels.models import Channel, UserChannel
from channels.services import promote_default
from core.idempotency import fingerprint
from market_data.models import Asset, AssetPrice
from market_data.services.quotes import QuoteBatch, lock_market_data, store_quotes
from snapshots.models import DailySnapshot
from snapshots.quote_uses import affected_closes
from snapshots.settlement import settle_day
from transactions.domain.ledger_writes import notify_ledger_change
from transactions.models import RedemptionReceipt, Transaction


@dataclass(frozen=True)
class ClosedHolding:
    """源渠道上已全部赎回的持仓。"""

    channel_name: str
    shares: Decimal
    cost: Decimal
    nav: Decimal
    day: dt.date


@dataclass(frozen=True)
class DemoFund:
    """一只演示基金的静态事实。

    字段口径与基金 App 的资产详情页一致：

    - ``cost``：**已确认**部分的持仓成本，作为 opening_balance 的 amount。
    - ``pending_amounts``：已提交但仍在确认中的定投金额，每笔一个元素，会写成
      ``status=pending`` 的买入交易，不计入持仓，只体现在「在途资金」里。
    - ``shares`` / ``nav``：已确认份额与最新净值，市值由二者相乘得出。
    - ``closed``：若该基金历史上曾托管转出 / 换渠道，填写源渠道的买入与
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

    closed: ClosedHolding | None = None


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
        closed=ClosedHolding(
            channel_name="蚂蚁基金",
            shares=Decimal("286.90"),
            cost=Decimal("441.23"),
            nav=Decimal("1.6142"),
            day=dt.date(2026, 11, 12),
        ),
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
            required=True,
            help="接收演示数据的账号",
        )
        parser.add_argument(
            "--reset",
            action="store_true",
            help="仅重建本命令生成的交易，并重新结算当天快照",
        )

    @transaction.atomic
    def handle(self, *args: Any, **options: Any) -> None:
        """命令入口。"""
        username: str = options["username"]
        self.reset: bool = options["reset"]
        self.changed_dates: list[dt.date] = []

        # The demo transaction also inserts shared prices. Acquire its own book
        # and every affected holder in one order, just like a bulk admin edit.
        lock_market_data(writing=True)
        user_model = get_user_model()
        try:
            owner = user_model.objects.only("pk").get(username=username)
            assets, prices = self._demo_quotes()
            affected = affected_closes(QuoteBatch(prices=tuple(prices)))
            users = lock_users({owner.pk, *affected})
            self.user = next(u for u in users if u.pk == owner.pk and u.username == username)
        except (user_model.DoesNotExist, StopIteration) as exc:
            raise CommandError(f"账号 {username!r} 不存在") from exc

        channels: list[UserChannel] = []
        for fund in DEMO_FUNDS:
            channel = self._ensure_channel(fund.channel_name)
            channels.append(channel)
            self._seed_fund(assets[fund.code], channel, fund)
            pending = sum(fund.pending_amounts, Decimal("0.00"))
            self.stdout.write(
                f"  {fund.code} {fund.name}  {fund.shares} 份 @ {fund.nav}（{fund.nav_date}）  "
                f"成本 {fund.cost}  在途 {pending}  渠道 {channel.display_name}"
            )

        if self.changed_dates:
            notify_ledger_change(self.user.pk, min(self.changed_dates))
        store_quotes(prices=prices)
        today = timezone.localdate()
        if self.reset or not DailySnapshot.objects.filter(user=self.user, date=today).exists():
            settle_day(self.user, today, force=True)
            self.stdout.write(f"  已结算 {today} 的快照")
        else:
            self.stdout.write(self.style.WARNING(f"已存在 {today} 的快照，交易变动后将自动重算"))

        names = "、".join(dict.fromkeys(c.display_name for c in channels))
        self.stdout.write(
            self.style.SUCCESS(
                f"完成：{len(DEMO_FUNDS)} 只基金已写入账号 {self.user.username}，渠道 {names}"
            )
        )

    # -- 各实体写入 --------------------------------------------------------

    @staticmethod
    def _demo_quotes() -> tuple[dict[str, Asset], list[AssetPrice]]:
        """只为缺失的演示净值准备写入，已有的共享行情保持原值。"""
        assets = {}
        prices = []
        for fund in DEMO_FUNDS:
            asset, _ = Asset.objects.get_or_create(
                code=fund.code, defaults={"name": fund.name, "type": Asset.Type.QDII}
            )
            if asset.currency != Asset.Currency.CNY:
                raise CommandError(f"{fund.code} 不是人民币资产，演示数据未写入")
            assets[fund.code] = asset
            if not AssetPrice.objects.filter(
                asset=asset, date=fund.nav_date, kind=AssetPrice.Kind.NAV
            ).exists():
                prices.append(
                    AssetPrice(
                        asset=asset,
                        date=fund.nav_date,
                        kind=AssetPrice.Kind.NAV,
                        price=fund.nav,
                        source=AssetPrice.Source.MANUAL,
                    )
                )
        return assets, prices

    def _ensure_channel(self, name: str) -> UserChannel:
        """优先复用同一预置平台的个人配置，保留之前已写入的演示渠道。"""
        user = self.user
        mine = UserChannel.objects.filter(user=user).select_related("preset")
        preset = Channel.objects.filter(name=name).first()
        if preset and (existing := mine.filter(preset=preset).first()):
            return existing
        if existing := mine.filter(preset=None, name=name).first():
            return existing
        if preset:
            channel = UserChannel.objects.create(user=user, preset=preset)
        else:
            kind = Channel.Type.THIRD_PARTY if name == "蚂蚁基金" else Channel.Type.DIRECT
            channel = UserChannel.objects.create(user=user, name=name, type=kind)
        if promote_default(user) == channel:
            channel.is_default = True
        return channel

    def _entry(
        self, asset: Asset, channel: UserChannel, tag: str, kind: str, **fields: Any
    ) -> tuple[Transaction, bool]:
        """用稳定的请求编号区分演示流水和同一基金的个人流水。"""
        key = uuid5(NAMESPACE_URL, f"fund-pooling/seed-demo-holdings/{asset.code}/{tag}")
        demo = Transaction.objects.filter(
            user=self.user,
            asset=asset,
            type=kind,
            client_request_id=key,
        )
        if self.reset:
            self.changed_dates.extend(demo.values_list("trade_date", flat=True))
            demo.delete()
        elif existing := demo.first():
            return existing, False
        if (
            kind == Transaction.Type.OPENING_BALANCE
            and Transaction.objects.filter(
                user=self.user,
                asset=asset,
                channel=channel,
                venue="otc",
                type=kind,
                status="confirmed",
            ).exists()
        ):
            raise CommandError(
                f"{asset.code} 在 {channel.display_name} 已有初始持仓，演示数据未写入"
            )
        entry = Transaction.objects.create(
            user=self.user,
            asset=asset,
            channel=channel,
            venue="otc",
            type=kind,
            client_request_id=key,
            notes="演示数据",
            **fields,
        )
        self.changed_dates.append(entry.trade_date)
        return entry, True

    def _seed_fund(self, asset: Asset, channel: UserChannel, fund: DemoFund) -> None:
        """区分已确认持仓、待确认定投和源渠道的已实现收益。"""
        self._entry(
            asset,
            channel,
            "opening",
            Transaction.Type.OPENING_BALANCE,
            status="confirmed",
            trade_date=OPENING_DATE,
            amount=fund.cost,
            shares=fund.shares,
            nav=fund.nav,
        )
        for index, amount in enumerate(fund.pending_amounts):
            self._entry(
                asset,
                channel,
                f"debit-{index}",
                Transaction.Type.BUY,
                status="pending",
                trade_date=timezone.localdate(),
                source=Transaction.Source.SIP,
                amount=amount,
            )
        if fund.closed:
            self._seed_redemption(asset, fund.closed)

    def _seed_redemption(self, asset: Asset, closed: ClosedHolding) -> None:
        """全额赎回同样产生一条成交回单，保留原渠道的历史成本和收益。"""
        source = self._ensure_channel(closed.channel_name)
        self._entry(
            asset,
            source,
            "source-opening",
            Transaction.Type.OPENING_BALANCE,
            status="confirmed",
            trade_date=OPENING_DATE,
            amount=closed.cost,
            shares=closed.shares,
        )
        amount = (closed.shares * closed.nav).quantize(Decimal("0.01"))
        facts = dict(
            confirm_date=closed.day,
            amount=amount,
            net_proceeds=amount,
            fee=Decimal("0.00"),
            shares=closed.shares,
            nav=closed.nav,
        )
        sale, created = self._entry(
            asset,
            source,
            "redemption",
            Transaction.Type.SELL,
            status="confirmed",
            trade_date=closed.day,
            **facts,
        )
        if created:
            assert sale.client_request_id is not None
            RedemptionReceipt.objects.create(
                transaction=sale,
                result_version=sale.updated_at,
                fx_rate=sale.fx_rate,
                client_request_id=sale.client_request_id,
                request_fingerprint=fingerprint(facts),
                remainder=RedemptionReceipt.Remainder.COMPLETE,
                **facts,
            )
