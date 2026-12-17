"""在上海业务日的实际执行日生成定投实扣。"""

from datetime import date
from typing import Any

from django.core.management.base import BaseCommand, CommandError, CommandParser
from django.utils import timezone

from market_data.calendar import SHANGHAI
from sips.services.scheduler import run_schedule


class Command(BaseCommand):
    """每日结束已过截止日的计划，再按原周期生成当天扣款。"""

    help = "结束过期定投计划，按执行日及账本实际名额生成待确认扣款"

    def add_arguments(self, parser: CommandParser) -> None:
        """可用指定交易日运行同一套调度。"""
        parser.add_argument("--date", type=date.fromisoformat, help="执行日期 YYYY-MM-DD，默认今天")

    def handle(self, **options: Any) -> None:
        """分计划提交；中断后对同一日期重跑即可。"""
        day = options["date"] or timezone.localdate(timezone=SHANGHAI)
        counts, errors = run_schedule(day)
        for error in errors:
            self.stderr.write(error)
        summary = (
            f"{day} 结束 {counts['ended']}，生成 {counts['created']}，"
            f"缺汇率 {counts['fx_unavailable']}，跳过 {counts['skipped']}"
        )
        if counts["errors"]:
            raise CommandError(f"{summary}，失败 {counts['errors']}")
        self.stdout.write(summary)
