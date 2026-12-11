"""每日结算：读取持仓流水与最新价格，写入每日快照。

用法：
    python manage.py settle_snapshot                       # 结算今天（已结算则跳过）
    python manage.py settle_snapshot --date 2026-11-25     # 补算指定日期
    python manage.py settle_snapshot --user alice          # 只结算指定用户
    python manage.py settle_snapshot --force               # 覆盖当日已有快照

口径以架构文档 §3.8 为唯一来源：

    净流入 = Σ(买入实扣金额，含费，按付款日)
           − Σ(净赎回款及应退款，按回单日)      CNY 折算
    在途   = Σ(截至当日已付款尚未确认或退款的金额)                          CNY
    当日收益 = (今日市值 + 今日在途) − (昨日市值 + 昨日在途)
             + 当日现金分红 − 当日净流入 − 当日转移手续费 − 当日新增初始持仓估值

「昨日」取最近一个有快照的日期，不是严格的日历昨天。当日有转移、缺价或缺汇率时
``daily_gain`` 置空并写入 ``daily_gain_reason``，快照本身照常落库——否则次日会拿
不连续的基准去差分。

价格同步依赖外部数据源适配器（尚未接入），本命令只使用库内已有价格；
缺价时按上述规则记空并在 reason 中说明。
"""

from __future__ import annotations

import datetime as dt
from decimal import Decimal
from typing import Any

from django.contrib.auth.models import User
from django.core.management.base import BaseCommand, CommandError, CommandParser
from django.utils import timezone

from portfolio.domain.ledger import CENT, ZERO, Ledger, load_ledger
from portfolio.domain.position import PositionTotals, calculate_positions
from portfolio.models import DailySnapshot, Transaction

# daily_gain_reason 的文案（最多 64 字符，见 DailySnapshot.daily_gain_reason）
# 前端会原样展示在「今日涨跌」的 -- 下方，因此保持简短。
REASON_OPENING = "初始持仓缺少估值价格或汇率"
REASON_TRANSFER = "当日发生转移，涨跌不计算"
REASON_MISSING_PRICE = "当日缺价格，涨跌无法计算"
REASON_MISSING_FX = "当日缺汇率，涨跌无法计算"
REASON_NO_PREVIOUS = "缺少前一日快照"
REASON_PREV_INCOMPLETE = "前一日快照缺数据"


def _between_snapshots(user: User, previous: dt.date, ledger: Ledger) -> tuple[Decimal, str]:
    """Remove capital movements on intervening dates when a daily snapshot was missed."""
    if (ledger.day - previous).days <= 1:
        return ZERO, ""
    adjustment = sum(
        (amount for day, amount in ledger.investor_flows.items() if previous < day < ledger.day),
        ZERO,
    )
    opening_costs: dict[dt.date, Decimal] = {}
    for event in ledger.settlements:
        if not previous < event.day < ledger.day:
            continue
        if event.order.type in (Transaction.Type.TRANSFER_OUT, Transaction.Type.TRANSFER_IN):
            return ZERO, "两次快照间发生转移，涨跌不计算"
        if event.order.type == Transaction.Type.OPENING_BALANCE:
            opening_costs[event.day] = opening_costs.get(event.day, ZERO) + event.amount * event.fx
    for day, cost in opening_costs.items():
        _, totals = calculate_positions(user, day, group="asset")
        if totals.opening_market_value is None:
            return ZERO, REASON_OPENING
        # Investor flows already subtract opening cost. Substitute the mark on the entry date.
        adjustment += cost - totals.opening_market_value
    return adjustment, ""


def _daily_change(
    user: User, ledger: Ledger, totals: PositionTotals, previous: DailySnapshot | None
) -> tuple[Decimal | None, Decimal | None, str]:
    """Separate price changes from cash flows and newly recorded opening balances."""
    if ledger.has_transfer:
        return None, None, REASON_TRANSFER
    if totals.opening_market_value is None:
        return None, None, REASON_OPENING
    if totals.missing_price or totals.missing_fx:
        return None, None, REASON_MISSING_PRICE if totals.missing_price else REASON_MISSING_FX
    if previous is None or previous.missing_price or previous.missing_fx:
        return None, None, REASON_NO_PREVIOUS if previous is None else REASON_PREV_INCOMPLETE

    between, reason = _between_snapshots(user, previous.date, ledger)
    if reason:
        return None, None, reason
    previous_base = previous.total_market_value + previous.in_transit
    gain = (
        totals.market_value
        + ledger.in_transit.quantize(CENT)
        - previous_base
        + ledger.cash_dividend
        - ledger.net_inflow.quantize(CENT)
        - ledger.transfer_fee
        - totals.opening_market_value
        + between
    ).quantize(CENT)
    percent = (
        (gain / previous_base * 100).quantize(Decimal("0.0001")) if previous_base > 0 else None
    )
    return gain, percent, ""


class Command(BaseCommand):
    """结算命令：按用户写入每日快照，并计算当日涨跌。"""

    help = "计算并写入每日快照（市值、成本、收益、在途、净流入、当日涨跌）"

    def add_arguments(self, parser: CommandParser) -> None:
        """追加 --date / --user / --force 参数。"""
        parser.add_argument(
            "--date",
            type=dt.date.fromisoformat,
            help="补跑指定日期（YYYY-MM-DD），不填则结算今天",
        )
        parser.add_argument(
            "--user",
            type=str,
            default=None,
            help="只结算指定用户名，不填则结算全部用户",
        )
        parser.add_argument(
            "--force",
            action="store_true",
            help="覆盖当日已有快照（默认跳过，保持「完整日期不改写」的约定）",
        )

    def handle(self, **options: Any) -> None:
        """命令入口：遍历用户逐个结算。"""
        target_date: dt.date = options["date"] or timezone.localdate()
        force: bool = options["force"]
        username: str | None = options["user"]

        users = User.objects.all().order_by("username")
        if username:
            users = users.filter(username=username)
            if not users.exists():
                raise CommandError(f"用户不存在：{username}")

        self.stdout.write(f"结算日期 {target_date.isoformat()}")
        settled = skipped = failed = 0

        for user in users:
            try:
                created = self._settle_user(user, target_date, force=force)
            except Exception as exc:  # noqa: BLE001 — 单个用户失败不能拖垮整批
                self.stderr.write(self.style.ERROR(f"  {user.username} 结算失败：{exc}"))
                failed += 1
                continue
            if created:
                settled += 1
            else:
                skipped += 1

        summary = f"完成：写入 {settled} 个用户，跳过 {skipped} 个"
        if failed:
            summary += f"，失败 {failed} 个"
            self.stderr.write(self.style.WARNING(summary))
        else:
            self.stdout.write(self.style.SUCCESS(summary))

    # ------------------------------------------------------------------
    # 单个用户
    # ------------------------------------------------------------------

    def _settle_user(self, user: User, day: dt.date, *, force: bool) -> bool:
        """结算一个用户，返回是否写入（False 表示跳过）。"""
        existing = DailySnapshot.objects.filter(user=user, date=day).first()
        if existing is not None and not force:
            self.stdout.write(f"  {user.username} {day} 已有快照，跳过")
            return False

        # ---- 持仓聚合（与总览 / 持仓表格同一套重放实现）----
        ledger = load_ledger(user, day)
        _, totals = calculate_positions(user, day, group="asset", ledger=ledger)
        in_transit = ledger.in_transit.quantize(CENT)
        net_inflow = ledger.net_inflow.quantize(CENT)
        previous = DailySnapshot.objects.filter(user=user, date__lt=day).order_by("-date").first()
        daily_gain, daily_gain_pct, reason = _daily_change(user, ledger, totals, previous)

        fields: dict[str, Any] = {
            "total_market_value": totals.market_value,
            "remaining_cost": totals.remaining_cost,
            "holding_gain": totals.holding_gain,
            "realized_gain": totals.realized_gain,
            "in_transit": in_transit,
            "net_inflow": net_inflow,
            "daily_gain": daily_gain,
            "daily_gain_pct": daily_gain_pct,
            "missing_price": totals.missing_price,
            "missing_fx": totals.missing_fx,
            "daily_gain_reason": reason,
        }

        if existing is None:
            DailySnapshot.objects.create(user=user, date=day, **fields)
            action = "写入"
        else:
            for key, value in fields.items():
                setattr(existing, key, value)
            existing.save(update_fields=list(fields))
            action = "覆盖"

        gain_text = f"{daily_gain}" if daily_gain is not None else f"--（{reason}）"
        self.stdout.write(
            f"  {user.username} {day} {action}：市值 {totals.market_value}，"
            f"累计收益 {totals.holding_gain + totals.realized_gain}，"
            f"当日涨跌 {gain_text}"
        )
        return True

    # ------------------------------------------------------------------
    # 资金口径
    # ------------------------------------------------------------------

    def _in_transit(self, user: User, day: dt.date) -> Decimal:
        """查询结算日仍在途的已扣款金额。"""
        return load_ledger(user, day).in_transit.quantize(CENT)

    def _net_inflow(self, user: User, day: dt.date) -> Decimal:
        """查询结算日实扣减净赎回款及应退款。"""
        return load_ledger(user, day).net_inflow.quantize(CENT)
