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

定时任务传 --sync，先获取账本需要的到期行情。单日历史补算先用库内价格，提交后再补缺少的行情。
"""

from __future__ import annotations

import datetime as dt
from typing import Any

from django.contrib.auth.models import User
from django.core.management.base import BaseCommand, CommandError, CommandParser
from django.db import transaction
from django.utils import timezone

from market_data.calendar import SHANGHAI
from portfolio.domain.valuation import settlement_cutoff
from quote_sync.services import sync_quotes
from snapshots.rebuilds import queue_day_quotes
from snapshots.settlement import settle_day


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
        parser.add_argument("--sync", action="store_true", help="结算前同步已到期的价格与汇率")
        parser.add_argument(
            "--force",
            action="store_true",
            help="覆盖当日已有快照（默认跳过，保持「完整日期不改写」的约定）",
        )

    def handle(self, **options: Any) -> None:
        """命令入口：遍历用户逐个结算。"""
        today = timezone.localdate(timezone=SHANGHAI)
        target_date: dt.date = options["date"] or today
        if target_date > today:
            raise CommandError("结算日期不能晚于今天")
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
                if options["sync"]:
                    sync_quotes(
                        user,
                        as_of=min(timezone.now(), settlement_cutoff(target_date)),
                        manual=False,
                    )
                created = self._settle_user(
                    user,
                    target_date,
                    force=force,
                    recover_quotes=target_date < today and not options["sync"],
                )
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
            raise CommandError(summary)
        else:
            self.stdout.write(self.style.SUCCESS(summary))

    # ------------------------------------------------------------------
    # 单个用户
    # ------------------------------------------------------------------

    @transaction.atomic
    def _settle_user(
        self, user: User, day: dt.date, *, force: bool, recover_quotes: bool = False
    ) -> bool:
        """结算一个用户，返回是否写入（False 表示跳过）。"""
        written = settle_day(user, day, force=force)
        if written and recover_quotes:
            queue_day_quotes(user, day)
        self.stdout.write(f"  {user.username} {day} {'已写入' if written else '已有快照，跳过'}")
        return written
