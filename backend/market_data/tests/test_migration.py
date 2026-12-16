"""The shared catalog can be installed before any personal ledger tables."""

from django.contrib.contenttypes.models import ContentType
from django.core.management import call_command
from django.db import connection
from django.test import TransactionTestCase

from market_data.models import Asset, AssetPrice, AssetRule, FxRate, TradingHoliday


class MarketDataMigrationTests(TransactionTestCase):
    """Exercise actual PostgreSQL creation, removal and reinstallation."""

    def test_standalone_market_data(self) -> None:
        """An empty market app creates its own tables without installing transactions."""
        self.addCleanup(call_command, "migrate", interactive=False, verbosity=0)
        call_command("migrate", "market_data", "zero", interactive=False, verbosity=0)
        models = (Asset, AssetPrice, AssetRule, FxRate, TradingHoliday)
        tables = connection.introspection.table_names()
        for model in models:
            self.assertNotIn(model._meta.db_table, tables)

        call_command("migrate", "market_data", interactive=False, verbosity=0)
        tables = connection.introspection.table_names()
        self.assertFalse(any(name.startswith("transactions_") for name in tables))
        self.assertIn("portfolio_quotesyncstate", tables)
        for model in models:
            self.assertIn(model._meta.db_table, tables)
            self.assertEqual(model._meta.db_table, f"market_data_{model._meta.model_name}")
            self.assertFalse(
                ContentType.objects.filter(
                    app_label__in=("portfolio", "transactions"), model=model._meta.model_name
                ).exists()
            )
        # No scheduling triggers should remain on the shared table while sips is absent.
        fund = Asset.objects.create(code="FUND", name="独立资产", type="index")
        Asset.objects.filter(pk=fund.pk).update(market="US")
        call_command("migrate", interactive=False, verbosity=0)
        self.assertEqual(Asset.objects.get(pk=fund.pk).market, "US")
        self.assertEqual(
            set(
                ContentType.objects.filter(app_label="market_data").values_list("model", flat=True)
            ),
            {m._meta.model_name for m in models},
        )
