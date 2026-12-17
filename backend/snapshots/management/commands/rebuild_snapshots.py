"""Process scheduled backfills and resume interrupted work without retrying failed jobs."""

from typing import Any

from django.core.management.base import BaseCommand
from django.db.models import Q

from snapshots.models import SnapshotRebuild
from snapshots.rebuilds import run_rebuild


class Command(BaseCommand):
    """Drain committed snapshot rebuilds that an application worker did not finish."""

    help = "执行历史缺口补算，接续因进程重启等原因尚未完成的快照重算任务"

    def handle(self, **_options: Any) -> None:
        """Take one pass over the queue, oldest first."""
        owners = SnapshotRebuild.objects.filter(
            Q(error="") | Q(quote_request__isnull=False)
        ).order_by("updated_at")
        for user_id in owners.values_list("user_id", flat=True):
            run_rebuild(user_id)
