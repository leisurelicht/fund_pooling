"""Backfill confirmed subscriptions and normalize daily SIP plans with settlement history."""

import django.db.models.deletion
from decimal import Decimal
from django.conf import settings
from django.db import migrations, models
from django.db.backends.base.schema import BaseDatabaseSchemaEditor
from django.db.migrations.state import StateApps


def backfill_confirmed_subscriptions(apps, schema_editor):
    """Old confirmed subscriptions had one gross payment and were confirmed in full."""
    transaction = apps.get_model("portfolio", "Transaction")
    transaction.objects.using(schema_editor.connection.alias).filter(
        type="buy", venue="otc", status="confirmed", confirmed_amount__isnull=True,
    ).update(confirmed_amount=models.F("amount"))


def normalize_daily_plans(apps: StateApps, schema_editor: BaseDatabaseSchemaEditor) -> None:
    plans = apps.get_model("portfolio", "SIPPlan").objects.using(schema_editor.connection.alias)
    plans.filter(frequency="daily").exclude(deduction_day=None, on_non_trading="postpone").update(
        deduction_day=None, on_non_trading="postpone"
    )


class Migration(migrations.Migration):

    dependencies = [
        ('portfolio', '0002_tradingholiday_channel_dailysnapshot_fxrate_sipplan_and_more'),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name='RedemptionReceipt',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('client_request_id', models.UUIDField()),
                ('confirm_date', models.DateField()),
                ('shares', models.DecimalField(decimal_places=4, max_digits=18)),
                ('nav', models.DecimalField(decimal_places=4, max_digits=12)),
                ('amount', models.DecimalField(decimal_places=2, max_digits=18)),
                ('fee', models.DecimalField(blank=True, decimal_places=2, max_digits=12, null=True)),
                ('net_proceeds', models.DecimalField(blank=True, decimal_places=2, max_digits=18, null=True)),
                ('fx_rate', models.DecimalField(decimal_places=6, max_digits=18)),
                ('remainder', models.CharField(choices=[('complete', '全部成交'), ('cancel', '余量取消'), ('defer', '余量延期')], max_length=8)),
                ('created_at', models.DateTimeField(auto_now_add=True)),
            ],
            options={
                'ordering': ['confirm_date', 'created_at', 'pk'],
            },
        ),
        migrations.CreateModel(
            name='SIPReconciliation',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('decision', models.CharField(choices=[('original', '仅原笔扣款'), ('replacement', '仅补位扣款'), ('both', '两笔均扣款')], max_length=12)),
                ('client_request_id', models.UUIDField()),
                ('occurred_at', models.DateTimeField(auto_now_add=True)),
            ],
        ),
        migrations.CreateModel(
            name='SIPStatusChange',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('previous_status', models.CharField(choices=[('pending', '待确认'), ('confirmed', '已确认'), ('failed', '整笔失败'), ('voided', '已撤销')], max_length=12)),
                ('new_status', models.CharField(choices=[('pending', '待确认'), ('confirmed', '已确认'), ('failed', '整笔失败'), ('voided', '已撤销')], max_length=12)),
                ('occurred_at', models.DateTimeField(auto_now_add=True)),
            ],
        ),
        migrations.AddField(
            model_name='sipplan',
            name='last_resumed_on',
            field=models.DateField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name='transaction',
            name='confirmed_amount',
            field=models.DecimalField(blank=True, decimal_places=2, max_digits=18, null=True),
        ),
        migrations.AddField(
            model_name='transaction',
            name='failed_on',
            field=models.DateField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name='transaction',
            name='net_proceeds',
            field=models.DecimalField(blank=True, decimal_places=2, max_digits=18, null=True),
        ),
        migrations.AlterField(
            model_name='transaction',
            name='amount',
            field=models.DecimalField(blank=True, decimal_places=2, max_digits=18, null=True),
        ),
        migrations.AlterField(
            model_name='transaction',
            name='fee',
            field=models.DecimalField(blank=True, decimal_places=2, default=Decimal('0.00'), max_digits=12, null=True),
        ),
        migrations.AlterField(
            model_name='transaction',
            name='shares',
            field=models.DecimalField(blank=True, decimal_places=4, max_digits=18, null=True),
        ),
        migrations.AlterField(
            model_name='transaction',
            name='status',
            field=models.CharField(choices=[('pending', '待确认'), ('confirmed', '已确认'), ('failed', '整笔失败'), ('voided', '已撤销')], default='pending', max_length=12),
        ),
        migrations.AddConstraint(
            model_name='transaction',
            constraint=models.CheckConstraint(condition=models.Q(('amount__isnull', False), models.Q(('status__in', ['pending', 'voided']), ('type', 'sell'), ('venue', 'otc')), _connector='OR'), name='amount_required_except_otc_sell'),
        ),
        migrations.AddConstraint(
            model_name='transaction',
            constraint=models.CheckConstraint(condition=models.Q(('shares__isnull', False), models.Q(('type', 'buy'), ('venue', 'otc'), models.Q(('status', 'confirmed'), _negated=True)), _connector='OR'), name='settled_transaction_requires_shares'),
        ),
        migrations.AddConstraint(
            model_name='transaction',
            constraint=models.CheckConstraint(condition=models.Q(('fee__isnull', False), models.Q(('type', 'sell'), ('venue', 'otc')), _connector='OR'), name='fee_required_except_otc_sell'),
        ),
        migrations.AddConstraint(
            model_name='transaction',
            constraint=models.CheckConstraint(condition=models.Q(models.Q(('fee__isnull', True), ('status', 'confirmed'), ('type', 'sell'), _negated=True), ('net_proceeds__isnull', False), _connector='OR'), name='settled_sell_requires_fee_or_net'),
        ),
        migrations.AddConstraint(
            model_name='transaction',
            constraint=models.CheckConstraint(condition=models.Q(('confirmed_amount__isnull', True), models.Q(('confirmed_amount__gte', 0), ('confirmed_amount__lte', models.F('amount')), ('type', 'buy'), ('venue', 'otc')), _connector='OR'), name='valid_subscription_amount'),
        ),
        migrations.AddConstraint(
            model_name='transaction',
            constraint=models.CheckConstraint(condition=models.Q(('net_proceeds__gte', 0)), name='net_non_negative'),
        ),
        migrations.AddConstraint(
            model_name='transaction',
            constraint=models.CheckConstraint(condition=models.Q(models.Q(('status', 'failed'), _negated=True), models.Q(('confirm_date__isnull', True), ('failed_on__gte', models.F('trade_date')), ('failed_on__isnull', False), ('venue', 'otc'), models.Q(models.Q(('amount__gt', 0), ('confirmed_amount', 0), ('confirmed_amount__isnull', False), ('type', 'buy')), models.Q(('amount', 0), ('amount__isnull', False), ('confirmed_amount__isnull', True), ('fee', 0), ('fee__isnull', False), ('nav__isnull', True), ('net_proceeds', 0), ('net_proceeds__isnull', False), ('shares__gt', 0), ('type', 'sell')), _connector='OR')), _connector='OR'), name='valid_failed_otc_transaction'),
        ),
        migrations.AddField(
            model_name='redemptionreceipt',
            name='transaction',
            field=models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='receipts', to='portfolio.transaction'),
        ),
        migrations.AddField(
            model_name='sipstatuschange',
            name='replacement',
            field=models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='replaced_changes', to='portfolio.transaction'),
        ),
        migrations.AddField(
            model_name='sipstatuschange',
            name='transaction',
            field=models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='status_changes', to='portfolio.transaction'),
        ),
        migrations.AddField(
            model_name='sipreconciliation',
            name='change',
            field=models.OneToOneField(on_delete=django.db.models.deletion.CASCADE, related_name='reconciliation', to='portfolio.sipstatuschange'),
        ),
        migrations.AddConstraint(
            model_name='redemptionreceipt',
            constraint=models.UniqueConstraint(fields=('transaction', 'client_request_id'), name='unique_redemption_receipt'),
        ),
        migrations.AddConstraint(
            model_name='redemptionreceipt',
            constraint=models.CheckConstraint(condition=models.Q(('amount__gte', 0), ('fee__gte', 0), ('fx_rate__gt', 0), ('nav__gt', 0), ('net_proceeds__gte', 0), ('shares__gt', 0), models.Q(('fee__isnull', False), ('net_proceeds__isnull', False), _connector='OR')), name='valid_receipt_amounts'),
        ),
        migrations.RunPython(backfill_confirmed_subscriptions, migrations.RunPython.noop),
        migrations.RunPython(normalize_daily_plans, migrations.RunPython.noop),
        migrations.AddConstraint(
            model_name="sipplan",
            constraint=models.CheckConstraint(
                condition=~models.Q(frequency="daily")
                | models.Q(deduction_day__isnull=True, on_non_trading="postpone"),
                name="daily_sip_schedule_fields",
            ),
        ),
    ]
