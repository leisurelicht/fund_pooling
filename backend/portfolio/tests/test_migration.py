"""Personal ledger integration with the existing market and channel tables."""

from datetime import date

from django.contrib.auth.models import User
from django.core.management import call_command
from django.db import connection
from django.db.models.deletion import ProtectedError
from django.test import TestCase, TransactionTestCase

from channels.models import UserChannel
from market_data.models import Asset, AssetPrice, AssetRule
from portfolio.models import SIPPlan, SnapshotPriceDependency, Transaction


class AssetRelationTests(TestCase):
    """Check both the physical PostgreSQL keys and the ORM's deletion policy."""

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


class LedgerMigrationTests(TransactionTestCase):
    """The ledger installs and removes both triggers together with its own tables."""

    def test_reinstall_ledger_against_existing_catalog(self) -> None:
        """An asset survives ledger removal and its SIP history works after reinstallation."""
        owner = User.objects.create_user("ledger", email="ledger@example.test")
        asset = Asset.objects.create(code="SIP", name="计划资产", type="index")
        channel = UserChannel.objects.create(user=owner, name="个人渠道", type="bank")
        self.addCleanup(call_command, "migrate", interactive=False, verbosity=0)
        call_command("migrate", "portfolio", "zero", interactive=False, verbosity=0)
        self.assertNotIn(SIPPlan._meta.db_table, connection.introspection.table_names())
        Asset.objects.filter(pk=asset.pk).update(market="US")
        with connection.cursor() as cursor:
            cursor.execute(
                "SELECT proname FROM pg_proc WHERE proname IN "
                "('portfolio_track_sip_terms', 'portfolio_track_subscription_terms', "
                "'portfolio_close_sip_window') AND pronamespace = current_schema()::regnamespace"
            )
            self.assertEqual(cursor.fetchall(), [])
        call_command("migrate", "portfolio", interactive=False, verbosity=0)
        asset.refresh_from_db()
        channel.refresh_from_db()
        self.assertEqual(asset.market, "US")

        day = date(2026, 1, 5)
        plan = SIPPlan.objects.create(
            user=owner, asset=asset, channel=channel, amount=100, start_date=day, frequency="daily"
        )
        order = Transaction.objects.create(
            user=owner,
            asset=asset,
            channel=channel,
            amount=100,
            sip_plan=plan,
            type="buy",
            trade_date=day,
            venue="otc",
            source="sip",
        )
        SIPPlan.objects.filter(pk=plan.pk).update(frequency="weekly", deduction_day=2)
        self.assertEqual(plan.past_schedules.get().frequency, "daily")
        Asset.objects.filter(pk=asset.pk).update(market="CN")
        self.assertEqual(plan.past_schedules.get(frequency="weekly").market, "US")
        Asset.objects.filter(pk=asset.pk).update(name="更新名称")
        self.assertEqual(plan.past_schedules.count(), 2)
        order.refresh_from_db()
        self.assertEqual((order.asset, order.sip_plan, order.channel), (asset, plan, channel))
        with self.assertRaises(ProtectedError):
            asset.delete()
