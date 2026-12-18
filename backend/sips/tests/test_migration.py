"""Exercise the two sides of the plan and ledger relationship against PostgreSQL."""

from datetime import date

from django.contrib.auth.models import User
from django.core.management import call_command
from django.db import connection
from django.db.models.deletion import ProtectedError
from django.test import TestCase, TransactionTestCase

from channels.models import UserChannel
from market_data.models import Asset
from sips.models import (
    SIPCreateRequest,
    SIPMissingRate,
    SIPPlan,
    SIPReconciliation,
    SIPScheduleWindow,
    SIPSlotOccupancy,
)
from snapshots.models import SnapshotPriceDependency
from transactions.models import Transaction, TransactionStatusChange


class SIPForeignKeyTests(TestCase):
    """Assert real foreign keys, including both directions between apps."""

    def test_plan_deductions_and_reconciliation_keys(self) -> None:
        """Every status, replacement, occupancy and review refers to the intended row."""
        with connection.cursor() as cursor:
            for model, field, target in (
                (SIPCreateRequest, "plan", SIPPlan),
                (SIPCreateRequest, "user", User),
                (Transaction, "sip_plan", SIPPlan),
                (SIPMissingRate, "plan", SIPPlan),
                (SIPScheduleWindow, "plan", SIPPlan),
                (SIPSlotOccupancy, "plan", SIPPlan),
                (SIPSlotOccupancy, "transaction", Transaction),
                (TransactionStatusChange, "transaction", Transaction),
                (TransactionStatusChange, "replacement", Transaction),
                (SIPReconciliation, "change", TransactionStatusChange),
                (SIPReconciliation, "reviewed_replacement", Transaction),
            ):
                with self.subTest(model=model, field=field):
                    self.assertIs(model._meta.get_field(field).related_model, target)
                    constraints = connection.introspection.get_constraints(
                        cursor, model._meta.db_table
                    )
                    self.assertIn(
                        (target._meta.db_table, target._meta.pk.column),
                        [
                            c["foreign_key"]
                            for c in constraints.values()
                            if c["columns"] == [field + "_id"]
                        ],
                    )


class SIPMigrationTests(TransactionTestCase):
    """The plan tables own both triggers and precede all transaction-linked records."""

    def _assert_plan_schema_before_transactions(self) -> None:
        tables = connection.introspection.table_names()
        self.assertNotIn(Transaction._meta.db_table, tables)
        self.assertIn(SIPCreateRequest._meta.db_table, tables)
        with connection.cursor() as cursor:
            columns = connection.introspection.get_table_description(cursor, SIPPlan._meta.db_table)
            constraints = connection.introspection.get_constraints(
                cursor, SIPCreateRequest._meta.db_table
            )
        plan_columns = {column.name for column in columns}
        self.assertNotIn("create_request_id", plan_columns)
        self.assertNotIn("create_fingerprint", plan_columns)
        self.assertIn("unique_sip_intent_per_user", constraints)
        self.assertIn("sip_request_single_outcome", constraints)
        self.assertIn("sip_pending_requests", constraints)

    def test_install_order_and_schedule_history(self) -> None:
        """Install plans, then the ledger and then the references back to the ledger."""
        owner = User.objects.create_user("ledger", email="ledger@example.test")
        asset = Asset.objects.create(code="SIP", name="计划资产", type="index")
        channel = UserChannel.objects.create(user=owner, name="个人渠道", type="bank")
        self.addCleanup(call_command, "migrate", interactive=False, verbosity=0)
        call_command("migrate", "sips", "zero", interactive=False, verbosity=0)
        tables = connection.introspection.table_names()
        self.assertNotIn(SIPPlan._meta.db_table, tables)
        self.assertNotIn(SIPCreateRequest._meta.db_table, tables)
        self.assertNotIn(Transaction._meta.db_table, tables)
        self.assertIn(SnapshotPriceDependency._meta.db_table, tables)
        Asset.objects.filter(pk=asset.pk).update(market="US")
        with connection.cursor() as cursor:
            cursor.execute(
                "SELECT proname FROM pg_proc WHERE proname IN "
                "('sips_track_sip_terms', 'sips_track_subscription_terms', "
                "'sips_close_sip_window') AND pronamespace = current_schema()::regnamespace"
            )
            self.assertEqual(cursor.fetchall(), [])
        call_command("migrate", "sips", "0001", interactive=False, verbosity=0)
        self._assert_plan_schema_before_transactions()
        asset.refresh_from_db()
        channel.refresh_from_db()
        self.assertEqual(asset.market, "US")

        day = date(2026, 1, 5)
        plan = SIPPlan.objects.create(
            user=owner,
            asset=asset,
            channel=channel,
            amount=100,
            start_date=day,
            frequency="daily",
        )
        call_command("migrate", "transactions", interactive=False, verbosity=0)
        tables = connection.introspection.table_names()
        self.assertIn(TransactionStatusChange._meta.db_table, tables)
        self.assertNotIn(SIPReconciliation._meta.db_table, tables)
        self.assertNotIn(SIPSlotOccupancy._meta.db_table, tables)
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
        call_command("migrate", "sips", interactive=False, verbosity=0)
        tables = connection.introspection.table_names()
        self.assertIn(SIPReconciliation._meta.db_table, tables)
        self.assertIn(SIPSlotOccupancy._meta.db_table, tables)
        self.assertEqual(plan.transactions.get(), order)
        self.assertEqual(asset.sip_plans.get(), plan)
        self.assertEqual(channel.sip_plans.get(), plan)
        self.assertEqual(owner.sip_plans.get(), plan)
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
        plan.delete()
        order.refresh_from_db()
        self.assertIsNone(order.sip_plan_id)
        self.assertEqual(order.channel, channel)
