"""Queue missing historical closes for the normal snapshot replay worker."""

from typing import Any

from django.core.management.base import BaseCommand

from snapshots.gaps import detect_snapshot_gaps


class Command(BaseCommand):
    """Discover gaps independently of transaction writes and the daily close."""

    help = "检查历史快照缺口，将最早漏结日期合并到各账本现有的重算任务"

    def handle(self, **_options: Any) -> None:
        """Only register work. The minute worker handles valuation and recovery."""
        queued = detect_snapshot_gaps()
        self.stdout.write(f"历史快照检查完成，新增或提前了 {queued} 个重算任务")
