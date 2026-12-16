"""快照应用及行情回补订阅。"""

from django.apps import AppConfig


class SnapshotsConfig(AppConfig):
    """每日估值、区间收益和缺口回补。"""

    name = "snapshots"
    verbose_name = "账本快照"

    def ready(self) -> None:
        """Register snapshot backfill for every market write, including provider batches."""
        # Load model-backed services only after Django has populated the app registry.
        from market_data.services.quotes import quotes_changed  # noqa: PLC0415
        from snapshots.repairs import repair_changed_quotes  # noqa: PLC0415

        quotes_changed.connect(repair_changed_quotes, dispatch_uid="snapshots.quote_repair")
