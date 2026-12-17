"""快照应用及行情回补订阅。"""

from django.apps import AppConfig


class SnapshotsConfig(AppConfig):
    """每日估值、区间收益和缺口回补。"""

    name = "snapshots"
    verbose_name = "账本快照"

    def ready(self) -> None:
        """Subscribe to ledger and quote changes while their write transactions are open."""
        # Load model-backed services only after Django has populated the app registry.
        from market_data.services.quotes import quotes_changed  # noqa: PLC0415
        from snapshots.rebuilds import queue_rebuild  # noqa: PLC0415
        from snapshots.repairs import repair_changed_quotes  # noqa: PLC0415
        from transactions.domain.ledger_writes import ledger_changed  # noqa: PLC0415

        ledger_changed.connect(queue_rebuild, dispatch_uid="snapshots.ledger_rebuild")
        quotes_changed.connect(repair_changed_quotes, dispatch_uid="snapshots.quote_repair")
