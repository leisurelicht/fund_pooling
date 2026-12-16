"""持仓管理应用的 AppConfig。"""

from django.apps import AppConfig


class PortfolioConfig(AppConfig):
    """交易、持仓、定投与账本快照。"""

    name = "portfolio"
    verbose_name = "持仓管理"

    def ready(self) -> None:
        """Register snapshot backfill for every market write, including provider batches."""
        # Load model-backed services only after Django has populated the app registry.
        from market_data.services.quotes import quotes_changed  # noqa: PLC0415
        from portfolio.domain.snapshots import repair_changed_quotes  # noqa: PLC0415

        quotes_changed.connect(repair_changed_quotes, dispatch_uid="portfolio.quote_repair")
