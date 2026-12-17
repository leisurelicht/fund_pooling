"""The shared catalog can be installed before any personal ledger tables."""

from django.contrib.contenttypes.models import ContentType
from django.core.management import call_command
from django.db import connection
from django.test import TestCase, TransactionTestCase

from market_data.models import Asset, AssetPrice, AssetRule, FxRate, TradingHoliday
from sips.models import SIPPlan
from snapshots.models import SnapshotPriceDependency
from transactions.models import Transaction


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
        self.assertIn("quote_sync_quotesyncstate", tables)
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


class AssetRelationTests(TestCase):
    """Compare the physical PostgreSQL references with the ORM relations."""

    def test_asset_foreign_keys(self) -> None:
        """All five consumers point directly to the only shared asset table."""
        with connection.cursor() as cursor:
            for model in (AssetRule, AssetPrice, Transaction, SIPPlan, SnapshotPriceDependency):
                with self.subTest(model=model):
                    constraints = connection.introspection.get_constraints(
                        cursor, model._meta.db_table
                    )
                    self.assertEqual(
                        [
                            c["foreign_key"]
                            for c in constraints.values()
                            if c["columns"] == ["asset_id"] and c["foreign_key"]
                        ],
                        [(Asset._meta.db_table, "id")],
                    )
                    self.assertIs(model._meta.get_field("asset").related_model, Asset)
