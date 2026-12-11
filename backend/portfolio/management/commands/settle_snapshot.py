"""每日结算：读取持仓流水与最新价格，写入每日快照。

用法：
    python manage.py settle_snapshot           # 结算今天（已结算则跳过）
    python manage.py settle_snapshot --date 2026-11-25  # 补算指定日期
"""

from __future__ import annotations

import datetime as dt
from typing import Any

from django.core.management.base import BaseCommand, CommandParser

# 一期暂不挂适配器，命令骨架先跑通，内部计算后续迭代
DRY_RUN_MSG = "结算命令骨架已就绪：适配器与重放逻辑在后续步实现"


class Command(BaseCommand):
    """结算命令：遍历用户写入每日快照。"""

    help = DRY_RUN_MSG

    def add_arguments(self, parser: CommandParser) -> None:
        """追加 --date 参数用于补跑历史日期。"""
        parser.add_argument(
            "--date",
            type=dt.date.fromisoformat,
            help="补跑指定日期（YYYY-MM-DD），不填则结算今天",
        )

    def handle(self, **options: Any) -> None:
        """命令入口。"""
        target_date = options["date"] or dt.date.today()
        self.stdout.write(f"{DRY_RUN_MSG} — target_date={target_date.isoformat()}")

        # 一期返回空，确保可重复跑不报错
