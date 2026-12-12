"""Bound historical skip attribution after an actual change to the plan's terms."""

from django.db import migrations, models

INSTALL = """
-- The old schema did not track bulk or partial updates to subscription terms.
-- The migration is the first trustworthy observation of their current version.
UPDATE portfolio_sipplan SET schedule_known_since = statement_timestamp();

-- Store only executable windows. Paused and blocked periods create no skips.
CREATE FUNCTION portfolio_close_sip_window(
    prior portfolio_sipplan, prior_market varchar, close_time timestamptz, continues boolean
) RETURNS void LANGUAGE sql AS $$
    INSERT INTO portfolio_sipschedulewindow
        (plan_id, schedule_known_since, ended_at, continues_cycle, market, start_date, last_resumed_on,
         frequency, deduction_day, on_non_trading, end_type, end_count, end_date)
    VALUES (prior.id, prior.schedule_known_since, close_time, continues, prior_market, prior.start_date,
            prior.last_resumed_on, prior.frequency, prior.deduction_day, prior.on_non_trading,
            prior.end_type, prior.end_count, prior.end_date);
$$;

CREATE FUNCTION portfolio_track_sip_terms() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF ROW(NEW.frequency, NEW.deduction_day, NEW.on_non_trading, NEW.start_date,
           NEW.end_type, NEW.end_count, NEW.end_date, NEW.asset_id, NEW.status, NEW.last_resumed_on)
       IS DISTINCT FROM
       ROW(OLD.frequency, OLD.deduction_day, OLD.on_non_trading, OLD.start_date,
           OLD.end_type, OLD.end_count, OLD.end_date, OLD.asset_id, OLD.status, OLD.last_resumed_on) THEN
        NEW.schedule_known_since := greatest(OLD.schedule_known_since, clock_timestamp());
        IF OLD.status = 'active' THEN
            PERFORM portfolio_close_sip_window(OLD, a.market, NEW.schedule_known_since,
                ROW(OLD.asset_id, OLD.status, OLD.start_date, OLD.last_resumed_on, OLD.frequency,
                    OLD.deduction_day, OLD.on_non_trading) IS NOT DISTINCT FROM
                ROW(NEW.asset_id, NEW.status, NEW.start_date, NEW.last_resumed_on, NEW.frequency,
                    NEW.deduction_day, NEW.on_non_trading))
            FROM portfolio_asset a WHERE a.id = OLD.asset_id AND a.status = 'normal';
        END IF;
    ELSE
        -- A stale ORM instance must not move a recorded revision backwards.
        NEW.schedule_known_since := greatest(OLD.schedule_known_since, NEW.schedule_known_since);
    END IF;
    RETURN NEW;
END;
$$;

CREATE TRIGGER portfolio_sip_terms_changed BEFORE UPDATE ON portfolio_sipplan
    FOR EACH ROW EXECUTE FUNCTION portfolio_track_sip_terms();

-- The joint calendar and eligibility also depend on the shared product.
CREATE FUNCTION portfolio_track_subscription_terms() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
    prior portfolio_sipplan;
    close_time timestamptz;
BEGIN
    FOR prior IN SELECT * FROM portfolio_sipplan WHERE asset_id = NEW.id ORDER BY id FOR UPDATE LOOP
        close_time := clock_timestamp();
        IF prior.status = 'active' AND OLD.status = 'normal' THEN
            PERFORM portfolio_close_sip_window(prior, OLD.market, close_time, false);
        END IF;
        UPDATE portfolio_sipplan SET schedule_known_since = close_time WHERE id = prior.id;
    END LOOP;
    RETURN NEW;
END;
$$;
CREATE TRIGGER portfolio_subscription_terms_changed AFTER UPDATE OF market, status ON portfolio_asset
    FOR EACH ROW WHEN (OLD.market IS DISTINCT FROM NEW.market OR OLD.status IS DISTINCT FROM NEW.status)
    EXECUTE FUNCTION portfolio_track_subscription_terms();
"""

UNINSTALL = """
DROP TRIGGER portfolio_subscription_terms_changed ON portfolio_asset;
DROP FUNCTION portfolio_track_subscription_terms();
DROP TRIGGER portfolio_sip_terms_changed ON portfolio_sipplan;
DROP FUNCTION portfolio_track_sip_terms();
DROP FUNCTION portfolio_close_sip_window(portfolio_sipplan, varchar, timestamptz, boolean);
"""


class Migration(migrations.Migration):
    """Keep user-facing terms and transaction history intact on upgrade."""

    dependencies = [("portfolio", "0006_quote_provider")]

    operations = [
        migrations.AddField(
            model_name="sipplan",
            name="schedule_known_since",
            field=models.DateTimeField(
                null=True, editable=False, help_text="可用当前排期解释历史的最早已知版本时间"
            ),
        ),
        migrations.CreateModel(
            name="SIPScheduleWindow",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("plan", models.ForeignKey(to="portfolio.sipplan", on_delete=models.CASCADE, related_name="past_schedules")),
                ("schedule_known_since", models.DateTimeField(null=True)),
                ("ended_at", models.DateTimeField()),
                ("continues_cycle", models.BooleanField(help_text="仅调整结束条件，原周期及申购资格连续")),
                ("market", models.CharField(max_length=2)),
                ("start_date", models.DateField()),
                ("last_resumed_on", models.DateField(null=True)),
                ("frequency", models.CharField(max_length=16)),
                ("deduction_day", models.PositiveSmallIntegerField(null=True)),
                ("on_non_trading", models.CharField(max_length=12)),
                ("end_type", models.CharField(max_length=12)),
                ("end_count", models.PositiveIntegerField(null=True)),
                ("end_date", models.DateField(null=True)),
            ],
            options={"ordering": ["-ended_at", "-pk"]},
        ),
        migrations.RunSQL(INSTALL, UNINSTALL),
    ]
