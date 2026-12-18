"""交易应用在 PostgreSQL 的建表归属与外键。"""

from uuid import uuid4

from django.apps import apps
from django.contrib.auth.models import User
from django.contrib.contenttypes.models import ContentType
from django.core.management import call_command
from django.db import connection, models
from django.test import TestCase, TransactionTestCase
from django.utils import timezone

from quote_sync.models import QuoteSyncState
from sips.models import SIPCreateRequest, SIPPlan, SIPReconciliation, SIPSlotOccupancy
from snapshots.models import DailySnapshot
from transactions.models import (
    RedemptionCancellation,
    RedemptionReceipt,
    Transaction,
    TransactionStatusChange,
)


class TransactionSchemaTests(TestCase):
    """交易历史只引用新表，模型、权限和数据库约束的归属一致。"""

    def test_ownership_and_foreign_keys(self) -> None:
        """检查模型实际表名、关联列与 PostgreSQL 约束，含定投对交易的引用。"""
        owned = {Transaction, TransactionStatusChange, RedemptionReceipt, RedemptionCancellation}
        self.assertEqual(set(apps.get_app_config("transactions").get_models()), owned)
        self.assertEqual(
            set(
                ContentType.objects.filter(app_label="transactions").values_list("model", flat=True)
            ),
            {model._meta.model_name for model in owned},
        )
        with connection.cursor() as cursor:
            tables = set(connection.introspection.table_names(cursor))
            for model in owned:
                self.assertEqual(model._meta.db_table, f"transactions_{model._meta.model_name}")
                self.assertNotIn(f"portfolio_{model._meta.model_name}", tables)
            for model in (*owned, SIPSlotOccupancy, SIPReconciliation):
                table = model._meta.db_table
                constraints = connection.introspection.get_constraints(cursor, table)
                self.assertFalse(any("portfolio" in name for name in constraints), table)
                for field in model._meta.local_concrete_fields:
                    if isinstance(field, models.ForeignKey):
                        assert field.related_model is not None
                        with self.subTest(table=table, column=field.column):
                            self.assertIn(
                                (field.related_model._meta.db_table, field.target_field.column),
                                [
                                    c["foreign_key"]
                                    for c in constraints.values()
                                    if c["columns"] == [field.column]
                                ],
                            )


class TransactionMigrationTests(TransactionTestCase):
    """只有直接依赖流水的定投记录跟随交易表回退。"""

    def test_reinstall_preserves_independent_tables(self) -> None:
        """定投创建请求、计划、日结表和行情同步记录均可独立保留。"""
        owner = User.objects.create_user("tx-owner", email="tx-owner@example.test")
        sync = QuoteSyncState.objects.create(user=owner)
        request = SIPCreateRequest.objects.create(
            user=owner,
            key=uuid4(),
            terms={"amount": "100.00"},
            original_asset_id=1,
            asset_name="测试基金",
            currency="CNY",
            channel_name="个人渠道",
            expires_at=timezone.now(),
        )
        self.addCleanup(call_command, "migrate", interactive=False, verbosity=0)
        call_command("migrate", "transactions", "zero", interactive=False, verbosity=0)
        tables = connection.introspection.table_names()
        self.assertIn(DailySnapshot._meta.db_table, tables)
        self.assertIn(SIPPlan._meta.db_table, tables)
        self.assertIn(SIPCreateRequest._meta.db_table, tables)
        self.assertNotIn(Transaction._meta.db_table, tables)
        self.assertNotIn(SIPSlotOccupancy._meta.db_table, tables)
        self.assertNotIn(SIPReconciliation._meta.db_table, tables)
        call_command("migrate", "sips", interactive=False, verbosity=0)
        self.assertEqual(SIPCreateRequest.objects.get(pk=request.pk).terms, request.terms)
        sync.refresh_from_db()
        self.assertEqual(sync.user, owner)
        self.assertFalse(Transaction.objects.exists())
        self.assertFalse(SIPSlotOccupancy.objects.exists())
        self.assertFalse(SIPReconciliation.objects.exists())
