"""每日结算：读取持仓流水与最新价格，写入每日快照。

用法：
    python manage.py settle_snapshot                       # 结算今天（已结算则跳过）
    python manage.py settle_snapshot --date 2026-11-25     # 补算指定日期
    python manage.py settle_snapshot --user alice          # 只结算指定用户
    python manage.py settle_snapshot --force               # 覆盖当日已有快照

口径以架构文档 §3.8 为唯一来源：

    净流入 = Σ(buy 金额 + 手续费，含 pending，按 trade_date)
           − Σ(sell 到账 − 手续费，按 confirm_date)      CNY 折算
    在途   = Σ(pending buy 金额)                          CNY
    当日收益 = (今日市值 + 今日在途) − (昨日市值 + 昨日在途)
             + 当日现金分红 − 当日净流入 − 当日转移手续费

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
from django.db import models
from django.utils import timezone

from portfolio.domain.position import calculate_positions
from portfolio.models import DailySnapshot, Transaction

ZERO = Decimal("0.00")

# daily_gain_reason 的文案（最多 64 字符，见 DailySnapshot.daily_gain_reason）
# 前端会原样展示在「今日涨跌」的 -- 下方，因此保持简短。
REASON_TRANSFER = "当日发生转移，涨跌不计算"
REASON_MISSING_PRICE = "当日缺价格，涨跌无法计算"
REASON_MISSING_FX = "当日缺汇率，涨跌无法计算"
REASON_NO_PREVIOUS = "缺少前一日快照"
REASON_PREV_INCOMPLETE = "前一日快照缺数据"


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
        _rows, totals = calculate_positions(user, day, include_zero=True)

        # ---- 资金口径 ----
        in_transit = self._in_transit(user, day)
        net_inflow = self._net_inflow(user, day)
        dividend = self._cash_dividend(user, day)
        has_transfer = self._has_transfer(user, day)
        transfer_fee = self._transfer_fee(user, day)

        # ---- 当日涨跌：判定能否计算，以及原因 ----
        previous = DailySnapshot.objects.filter(user=user, date__lt=day).order_by("-date").first()

        daily_gain: Decimal | None = None
        daily_gain_pct: Decimal | None = None
        reason = ""

        if has_transfer:
            # 场外转场内会切换取价口径，折溢价差不是收益
            reason = REASON_TRANSFER
        elif totals.missing_price > 0:
            reason = REASON_MISSING_PRICE
        elif totals.missing_fx > 0:
            reason = REASON_MISSING_FX
        elif previous is None:
            reason = REASON_NO_PREVIOUS
        elif previous.missing_price > 0 or previous.missing_fx > 0:
            # 前一日自己就缺数据，市值不完整，拿来做基准会把缺口算成当天涨跌
            reason = REASON_PREV_INCOMPLETE
        else:
            today_base = totals.market_value + in_transit
            previous_base = previous.total_market_value + previous.in_transit
            daily_gain = (
                today_base - previous_base + dividend - net_inflow - transfer_fee
            ).quantize(Decimal("0.01"))
            if previous_base > 0:
                daily_gain_pct = (daily_gain / previous_base * 100).quantize(Decimal("0.0001"))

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
        """在途 = Σ(pending buy 金额)，CNY，只算「钱已付、份额未确认」的买入。

        按 ``trade_date__lte=day`` 截止，保证补跑历史日期时得到的是当日的在途。
        """
        total = Transaction.objects.filter(
            user=user,
            status=Transaction.Status.PENDING,
            type=Transaction.Type.BUY,
            trade_date__lte=day,
        ).aggregate(total=models.Sum(models.F("amount") * models.F("fx_rate")))["total"]
        return Decimal(total or ZERO).quantize(Decimal("0.01"))

    def _net_inflow(self, user: User, day: dt.date) -> Decimal:
        """净流入：买入含手续费按 trade_date，卖出到账（扣手续费）按 confirm_date。

        ``confirm_date`` 允许为空（录入时未必填），此时退回按 ``trade_date``
        归属——否则份额已经离场、钱却不进净流入，当日涨跌会凭空少一大截。
        """
        bought = (
            Transaction.objects.filter(
                user=user,
                type=Transaction.Type.BUY,
                trade_date=day,
            )
            .exclude(status=Transaction.Status.VOIDED)
            .aggregate(
                total=models.Sum((models.F("amount") + models.F("fee")) * models.F("fx_rate"))
            )["total"]
        )
        sold = (
            Transaction.objects.filter(
                user=user,
                type=Transaction.Type.SELL,
                status=Transaction.Status.CONFIRMED,
            )
            .filter(
                models.Q(confirm_date=day) | models.Q(confirm_date__isnull=True, trade_date=day)
            )
            .aggregate(
                total=models.Sum((models.F("amount") - models.F("fee")) * models.F("fx_rate"))
            )["total"]
        )
        return (Decimal(bought or ZERO) - Decimal(sold or ZERO)).quantize(Decimal("0.01"))

    def _cash_dividend(self, user: User, day: dt.date) -> Decimal:
        """当日现金分红，按除息日（trade_date）计入，CNY。红利再投不进公式。"""
        total = Transaction.objects.filter(
            user=user,
            type=Transaction.Type.CASH_DIVIDEND,
            status=Transaction.Status.CONFIRMED,
            trade_date=day,
        ).aggregate(total=models.Sum(models.F("amount") * models.F("fx_rate")))["total"]
        return Decimal(total or ZERO).quantize(Decimal("0.01"))

    def _has_transfer(self, user: User, day: dt.date) -> bool:
        """当日是否发生过转移（场内外切换会改变取价口径）。"""
        return (
            Transaction.objects.filter(
                user=user,
                type__in=[Transaction.Type.TRANSFER_OUT, Transaction.Type.TRANSFER_IN],
                trade_date=day,
            )
            .exclude(status=Transaction.Status.VOIDED)
            .exists()
        )

    def _transfer_fee(self, user: User, day: dt.date) -> Decimal:
        """当日转移手续费，CNY。"""
        total = (
            Transaction.objects.filter(
                user=user,
                type__in=[Transaction.Type.TRANSFER_OUT, Transaction.Type.TRANSFER_IN],
                trade_date=day,
            )
            .exclude(status=Transaction.Status.VOIDED)
            .aggregate(total=models.Sum(models.F("fee") * models.F("fx_rate")))["total"]
        )
        return Decimal(total or ZERO).quantize(Decimal("0.01"))
