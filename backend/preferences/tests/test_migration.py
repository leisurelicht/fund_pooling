"""账号偏好可以独立重建。"""

from django.contrib.auth.models import User
from django.core.management import call_command
from django.db import connection
from django.test import TransactionTestCase

from preferences.models import UserPreferences
from quote_sync.models import QuoteSyncState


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
