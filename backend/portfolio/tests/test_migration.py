"""Personal ledger integration with the existing market and channel tables."""

from django.contrib.auth.models import User
from django.core.management import call_command
from django.db import connection
from django.test import TestCase, TransactionTestCase

from market_data.models import Asset, AssetPrice, AssetRule
from portfolio.models import QuoteSyncState
from preferences.models import UserPreferences
from sips.models import SIPPlan
from snapshots.models import SnapshotPriceDependency
from transactions.models import Transaction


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


class PreferencesMigrationTests(TransactionTestCase):
    """账号偏好能独立安装，不参与行情同步状态的建表和删除。"""

    def test_rebuild_preferences_without_touching_sync_state(self) -> None:
        """核对两张表各自引用用户，重建偏好表后账本状态仍可查询。"""
        owner = User.objects.create_user("viewer", email="viewer@example.test")
        UserPreferences.objects.create(user=owner, theme="dark")
        state = QuoteSyncState.objects.create(user=owner)
        with connection.cursor() as cursor:
            for model in (UserPreferences, QuoteSyncState):
                table = model._meta.db_table
                constraints = connection.introspection.get_constraints(cursor, table)
                user_keys = [c for c in constraints.values() if c["columns"] == ["user_id"]]
                self.assertTrue(any(c["unique"] for c in user_keys), table)
                self.assertIn((User._meta.db_table, "id"), [c["foreign_key"] for c in user_keys])
        self.addCleanup(call_command, "migrate", interactive=False, verbosity=0)
        call_command("migrate", "preferences", "zero", interactive=False, verbosity=0)
        self.assertNotIn(UserPreferences._meta.db_table, connection.introspection.table_names())
        state.refresh_from_db()
        self.assertEqual(state.user, owner)
        call_command("migrate", "preferences", interactive=False, verbosity=0)
        self.assertEqual(UserPreferences.for_user(owner).theme, "system")
        self.assertFalse(UserPreferences.objects.exists())
        self.assertEqual(QuoteSyncState.objects.get(user=owner).pk, state.pk)
