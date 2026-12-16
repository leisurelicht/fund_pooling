"""Coverage of enabled public sources, due-day selection and snapshot repair."""

from datetime import date, datetime, time, timedelta
from decimal import Decimal
from unittest.mock import patch

from django.contrib.auth.models import User
from django.test import SimpleTestCase, TestCase
from django.urls import reverse

from channels.models import UserChannel
from portfolio.domain import nyse_core_close
from portfolio.domain.position import calculate_positions
from portfolio.domain.snapshots import settle_day, store_quotes
from portfolio.domain.valuation import Calendar
from portfolio.models import (
    Asset,
    AssetPrice,
    AssetRule,
    DailySnapshot,
    FxRate,
    Transaction,
    UserSettings,
)
from portfolio.quotes import sources
from portfolio.quotes.sync import sync_quotes


class SourceTests(SimpleTestCase):
    """Representative wire payloads contain both usable marks and misleading alternatives."""

    day = date(2026, 12, 9)

    def test_mainland_spring_festival_exchange_dates(self) -> None:
        """The exchanges can close on a weekday outside the statutory holiday."""
        calendar = Calendar()
        for before, extra, reopening in [
            (date(2004, 1, 16), [19, 20, 21], date(2004, 1, 29)),
            (date(2005, 2, 4), [7, 8], date(2005, 2, 16)),
            (date(2006, 1, 25), [26, 27], date(2006, 2, 6)),
            (date(2024, 2, 8), [9], date(2024, 2, 19)),
        ]:
            with self.subTest(year=before.year):
                self.assertTrue(calendar.is_open("CN", before))
                self.assertTrue(calendar.is_open("CN", reopening))
                for d in extra:
                    day = before.replace(day=d)
                    self.assertFalse(calendar.is_open("CN", day))
                    self.assertFalse(calendar.is_open("CN_US", day))

    def test_nyse_historical_holidays_and_special_closures(self) -> None:
        """Juneteenth starts in 2022. Full-day closures override normal weekdays."""
        for open_day in [date(2021, 6, 18), date(2021, 12, 31), date(2022, 6, 17)]:
            self.assertEqual(nyse_core_close(open_day), time(16))
        for closed in [
            date(2004, 6, 11),
            date(2007, 1, 2),
            date(2012, 10, 29),
            date(2012, 10, 30),
            date(2018, 12, 5),
            date(2022, 6, 20),  # Sunday holiday observed on Monday
            date(2023, 6, 19),
            date(2025, 1, 9),
            date(2027, 6, 18),  # Saturday holiday observed on Friday
        ]:
            with self.subTest(day=closed):
                self.assertIsNone(nyse_core_close(closed))
                self.assertFalse(Calendar().is_open("CN_US", closed))

    def test_nyse_core_session_uses_local_schedule_and_dst(self) -> None:
        """Check core equity hours against NYSE dates, including observed holidays."""
        for day, end, shanghai_hour in [
            (date(2004, 11, 26), 13, 2),
            (date(2025, 7, 3), 13, 1),
            (date(2026, 7, 2), 16, 4),
            (date(2026, 11, 25), 16, 5),
            (date(2026, 11, 27), 13, 2),
            (date(2026, 12, 24), 13, 2),
            (date(2027, 11, 26), 13, 2),
            (date(2028, 7, 3), 13, 1),
        ]:
            with self.subTest(day=day):
                self.assertEqual(nyse_core_close(day), time(end))
                at = datetime.combine(
                    day + timedelta(days=1), time(shanghai_hour), tzinfo=sources.SHANGHAI
                )
                self.assertLess(Calendar.at(at - timedelta(minutes=1)).closed_through["US"], day)
                self.assertEqual(Calendar.at(at).closed_through["US"], day)
        for holiday in [
            date(2026, 7, 3),
            date(2026, 11, 26),
            date(2026, 12, 25),
            date(2027, 12, 24),
        ]:
            with self.subTest(holiday=holiday):
                self.assertIsNone(nyse_core_close(holiday))
                self.assertFalse(Calendar().is_open("CN_US", holiday))

    def test_unit_nav_date_currency_and_precision(self) -> None:
        """Decode the source's Shanghai midnight and do not read cumulative NAV or trade FX."""
        js = (
            'var fS_code="003718";var fS_name="易方达标普500指数美元汇A";'
            'var Data_netWorthTrend=[{"x":1796745600000,"y":0.4413}];'
            "var Data_ACWorthTrend=[[1796745600000,22.34]];"
        )
        profile = 'var fundCodeStr="003718"; var currency="美元";'
        asset = Asset(code="003718", currency="USD")
        with patch.object(sources, "_read", side_effect=[js, profile]):
            self.assertEqual(
                sources.fund_prices(asset, "nav", {self.day}), {self.day: Decimal("0.4413")}
            )
        asset.currency = "CNY"
        for mismatch in [
            profile,
            profile.replace("美元", "港元"),
            profile.replace("美元", ""),
            profile.replace("003718", "161125"),
        ]:
            with patch.object(sources, "_read", side_effect=[js, mismatch]):
                with self.assertRaises(sources.QuoteSourceError):
                    sources.fund_prices(asset, "nav", {self.day})

    def test_unadjusted_close_only(self) -> None:
        """The third field of the unadjusted bar is the close in exchange currency."""
        wire = (
            '{"code":0,"data":{"sh510300":{"qt":{"sh510300":["1","沪深ETF","510300"]},'
            '"day":[["2026-12-09","4.100","4.077"]],'
            '"qfqday":[["2026-12-09","8.100","8.077"]]}}}'
        )
        with patch.object(sources, "_read", return_value=wire):
            self.assertEqual(
                sources.fund_prices(Asset(code="510300"), "close", {self.day}),
                {self.day: Decimal("4.077")},
            )

    def test_ecb_requires_two_legs_from_the_same_day(self) -> None:
        """Skip a missing USD leg and a mismatched EUR denominator without inventing FX."""
        csv = (
            "KEY,CURRENCY,TIME_PERIOD,OBS_VALUE\n"
            "EXR.D.CNY.EUR.SP00.A,CNY,2026-12-09,7.2617\n"
            "EXR.D.USD.CNY.SP00.A,USD,2026-12-09,1.0880\n"
            "EXR.D.CNY.EUR.SP00.A,CNY,2026-12-11,7.2284\n"
            "EXR.D.USD.EUR.SP00.A,USD,2026-12-11,1.0820\n"
        )
        latest = date(2026, 12, 11)
        with patch.object(sources, "_read", return_value=csv):
            self.assertEqual(
                sources.usd_cny_rates({self.day, latest}), {latest: Decimal("6.680591")}
            )

    def test_ecb_target_holidays_and_publication_time(self) -> None:
        """Good Friday, Easter Monday and the pre-release trading day use the preceding mark."""
        self.assertEqual(sources.ecb_reference_day(date(2026, 4, 6)), date(2026, 4, 2))
        self.assertEqual(
            sources.latest_ecb_day(datetime(2026, 12, 11, 22, 59, tzinfo=sources.SHANGHAI)),
            date(2026, 12, 10),
        )


class QuoteSyncTests(TestCase):
    """Exercise the authenticated sync action with shared prices and per-user status."""

    start = date(2026, 12, 9)
    late = date(2026, 12, 10)
    friday = date(2026, 12, 11)
    now = datetime(2026, 12, 12, 11, tzinfo=sources.SHANGHAI)

    def setUp(self) -> None:
        """Two held funds with different disclosure schedules and one manual USD rate."""
        self.user = User.objects.create_user("sync", email="sync@example.test")
        self.client.force_login(self.user)
        channel = UserChannel.objects.create(user=self.user, name="测试", type="bank")
        self.nav = Asset.objects.create(code="021000", type="qdii")
        self.second = Asset.objects.create(code="000834", type="qdii")
        AssetRule.objects.create(
            asset=self.nav,
            effective_from=self.start,
            announcement="公告",
            nav_calendar="CN_US",
            nav_lag_days=1,
        )
        for fund in (self.nav, self.second):
            Transaction.objects.create(
                user=self.user,
                asset=fund,
                channel=channel,
                type="buy",
                status="confirmed",
                venue="otc",
                trade_date=self.start,
                amount=10,
                shares=1,
            )
        self.manual = AssetPrice.objects.create(
            asset=self.nav, kind="nav", date=self.start, price="2.2222", source="manual"
        )

    def test_partial_failure_retry_manual_and_snapshot(self) -> None:
        """Retry repairs an overdue price and its old snapshot without replacing a manual input."""
        settle_day(self.user, self.late)
        seen: dict[str, set[date]] = {}

        def prices(asset: Asset, _kind: str, days: set[date]) -> dict[date, Decimal]:
            seen[asset.code] = days
            if asset == self.second:
                raise sources.QuoteSourceError("演示断流")
            return {d: Decimal("2.0081") for d in days}

        with (
            patch("portfolio.quotes.sync.timezone.now", return_value=self.now),
            patch.object(sources, "fund_prices", side_effect=prices),
            patch.object(sources, "usd_cny_rates", return_value={self.friday: Decimal("6.680591")}),
        ):
            response = self.client.post(reverse("portfolio:asset-sync"))
        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertEqual(seen[self.nav.code], {self.late})
        self.assertEqual((body["price"]["success"], body["price"]["failed"]), (1, 1))
        self.assertEqual(body["fx"], {"success": 1, "failed": 0})
        settings = UserSettings.objects.get(user=self.user)
        self.assertEqual(settings.last_sync_failures, body["price"]["failures"])
        price_time, fx_time = settings.price_synced_at, settings.fx_synced_at
        self.assertIsNotNone(price_time)
        self.manual.refresh_from_db()
        self.assertEqual((self.manual.price, self.manual.source), (Decimal("2.2222"), "manual"))

        with (
            patch.object(sources, "fund_prices", return_value={}),
            patch.object(sources, "usd_cny_rates") as skipped_fx,
        ):
            sync_quotes(self.user, as_of=self.now)
            skipped_fx.assert_not_called()
        settings.refresh_from_db()
        self.assertEqual((settings.price_synced_at, settings.fx_synced_at), (price_time, fx_time))
        with patch.object(
            sources,
            "fund_prices",
            side_effect=lambda _a, _k, days: {d: Decimal("5.4279") for d in days},
        ):
            sync_quotes(self.user, as_of=self.now)
        self.assertEqual(DailySnapshot.objects.get(user=self.user, date=self.late).missing_price, 0)
        settings.refresh_from_db()
        self.assertEqual(settings.last_sync_failures, [])
        with (
            patch.object(sources, "fund_prices") as repeats,
            patch.object(sources, "usd_cny_rates") as repeat_fx,
        ):
            result = sync_quotes(self.user, as_of=self.now)
            repeats.assert_not_called()
            repeat_fx.assert_not_called()
        self.assertEqual(result["price"], {"success": 0, "failed": 0, "failures": []})
        self.assertEqual(FxRate.objects.get().provider, sources.FX_PROVIDER)

    def test_disabled_sources_keep_manual_rate_and_never_fetch(self) -> None:
        """Offline operation and shared manual FX are respected across retries."""
        FxRate.objects.create(base="USD", quote="CNY", date=self.friday, rate=7, source="manual")
        UserSettings.objects.create(user=self.user, price_sync_enabled=False, fx_sync_enabled=False)
        with (
            patch.object(sources, "fund_prices") as prices,
            patch.object(sources, "usd_cny_rates") as fx,
        ):
            sync_quotes(self.user, as_of=self.now)
            UserSettings.objects.filter(user=self.user).update(fx_sync_enabled=True)
            sync_quotes(self.user, as_of=self.now)
            prices.assert_not_called()
            fx.assert_not_called()
        self.assertEqual(FxRate.objects.get().rate, 7)


class SyncTargetTests(TestCase):
    """Regression cases for live session cutoffs, reopened positions and old unindexed holes."""

    mon = date(2026, 12, 7)
    tue = date(2026, 12, 8)
    wed = date(2026, 12, 9)
    fri = date(2026, 12, 11)

    def setUp(self) -> None:
        """A T+0 position with a manual opening-day mark."""
        self.user = User.objects.create_user("targets", email="targets@example.test")
        self.channel = UserChannel.objects.create(user=self.user, name="one")
        self.asset = Asset.objects.create(code="000001", type="index")
        UserSettings.objects.create(user=self.user, fx_sync_enabled=False)
        self.order("buy", self.mon)
        AssetPrice.objects.create(asset=self.asset, kind="nav", date=self.mon, price=10)

    def order(self, kind: str, day: date) -> None:
        """One unit settled on its trade day."""
        Transaction.objects.create(
            user=self.user,
            channel=self.channel,
            asset=self.asset,
            type=kind,
            status="confirmed",
            venue="otc",
            trade_date=day,
            fee=0,
            amount=10,
            shares=1,
        )

    def test_intraday_nav_and_reopening(self) -> None:
        """Wait for the market, accept a published evening NAV, require it at day-end."""
        with patch.object(sources, "fund_prices", return_value={}) as pull:
            for hour, minute, expected in [(8, 0, 0), (19, 0, 0), (23, 50, 1)]:
                as_of = datetime(2026, 12, 8, hour, minute, tzinfo=sources.SHANGHAI)
                result = sync_quotes(self.user, as_of=as_of)
                self.assertEqual(result["price"]["failed"], expected)  # type: ignore[index]
                if hour == 8:  # noqa: PLR2004
                    pull.assert_not_called()
        self.order("sell", self.wed)
        self.order("buy", self.fri)
        as_of = datetime(2026, 12, 11, 23, 55, tzinfo=sources.SHANGHAI)
        with patch.object(
            sources, "fund_prices", return_value={self.tue: Decimal(10), self.fri: Decimal(11)}
        ) as pull:
            result = sync_quotes(self.user, as_of=as_of)
            pull.assert_called_once_with(self.asset, "nav", {self.tue, self.fri})
            self.assertEqual(result["price"], {"success": 1, "failed": 0, "failures": []})

    def test_new_york_underlying_has_not_closed_at_shanghai_close(self) -> None:
        """The applicable market day comes from the product's NAV calendar."""
        AssetRule.objects.create(
            asset=self.asset,
            effective_from=self.mon,
            announcement="美股净值",
            nav_calendar="US",
            nav_lag_days=0,
        )
        with patch.object(sources, "fund_prices", return_value={}) as pull:
            sync_quotes(self.user, as_of=datetime(2026, 12, 8, 23, 55, tzinfo=sources.SHANGHAI))
            pull.assert_not_called()
            sync_quotes(self.user, as_of=datetime(2026, 12, 9, 8, tzinfo=sources.SHANGHAI))
            pull.assert_called_once_with(self.asset, "nav", {self.tue})

    def test_legacy_closed_position_and_per_user_fx(self) -> None:
        """Recover an old missing price and FX after sale; unrelated books are never requested."""
        self.asset.currency = "USD"
        self.asset.save(update_fields=["currency"])
        self.asset.prices.all().delete()
        UserSettings.objects.filter(user=self.user).update(fx_sync_enabled=True)
        settle_day(self.user, self.mon)
        snap = DailySnapshot.objects.get(user=self.user)
        self.assertEqual((snap.missing_price, snap.missing_fx), (1, 1))
        snap.price_dependencies.all().delete()
        snap.fx_dependencies.all().delete()
        snap.valuation_inputs = snap.return_inputs = None
        snap.save(update_fields=["valuation_inputs", "return_inputs"])
        self.order("sell", self.wed)
        other = User.objects.create_user("elsewhere", email="elsewhere@example.test")
        unrelated = Asset.objects.create(code="999999", type="index")
        channel = UserChannel.objects.create(user=other, name="other")
        Transaction.objects.create(
            user=other,
            channel=channel,
            asset=unrelated,
            type="buy",
            status="confirmed",
            venue="otc",
            trade_date=self.mon,
            amount=12,
            shares=1,
        )
        settle_day(other, self.mon)
        other_snap = DailySnapshot.objects.get(user=other)
        other_snap.valuation_inputs = other_snap.return_inputs = None
        other_snap.save(update_fields=["valuation_inputs", "return_inputs"])
        with (
            patch.object(
                sources,
                "fund_prices",
                side_effect=lambda _a, _k, days: {day: Decimal(11) for day in days},
            ) as pull,
            patch.object(sources, "usd_cny_rates", return_value={self.mon: Decimal(7)}) as fx,
        ):
            sync_quotes(
                self.user,
                as_of=datetime(2026, 12, 11, 23, 55, tzinfo=sources.SHANGHAI),
                manual=False,
            )
            self.assertEqual(pull.call_count, 1)
            self.assertEqual(pull.call_args.args[:2], (self.asset, "nav"))
            fx.assert_called_once_with({self.mon})
        snap.refresh_from_db()
        other_snap.refresh_from_db()
        self.assertEqual((snap.missing_price, snap.missing_fx, snap.total_market_value), (0, 0, 77))
        self.assertEqual(other_snap.missing_price, 1)

    def test_latest_price_retires_only_obsolete_failure_days(self) -> None:
        """Keep an actual held-day history gap while dropping obsolete snapshot alternatives."""
        self.order("sell", self.tue)
        self.order("buy", self.fri)
        self.asset.prices.all().delete()
        settle_day(self.user, self.fri)
        snap = DailySnapshot.objects.get(user=self.user)
        self.assertEqual(snap.price_dependencies.count(), 3)
        as_of = datetime(2026, 12, 12, 10, tzinfo=sources.SHANGHAI)
        with patch.object(sources, "fund_prices", return_value={self.fri: Decimal(12)}):
            response = sync_quotes(self.user, as_of=as_of)
        snap.refresh_from_db()
        self.assertEqual(snap.total_market_value, 12)
        self.assertFalse(snap.price_dependencies.exists())
        failures = [
            {
                "code": self.asset.code,
                "kind": "nav",
                "date": str(self.mon),
                "reason": "行情源缺少到期价格",
            }
        ]
        self.assertEqual(response["price"], {"success": 0, "failed": 1, "failures": failures})
        self.assertEqual(UserSettings.objects.get(user=self.user).last_sync_failures, failures)

    def test_stored_manual_quotes_restore_old_snapshot_without_network(self) -> None:
        """A sold foreign position reuses both local observations without changing frozen units."""
        self.asset.prices.all().delete()
        self.asset.currency = "USD"
        self.asset.save(update_fields=["currency"])
        settle_day(self.user, self.mon)
        snap = DailySnapshot.objects.get(user=self.user)
        snap.price_dependencies.all().delete()
        snap.fx_dependencies.all().delete()
        snap.valuation_inputs = snap.return_inputs = None
        snap.save(update_fields=["valuation_inputs", "return_inputs"])
        self.order("sell", self.tue)
        mark = AssetPrice.objects.create(
            asset=self.asset, kind="nav", date=self.mon, price=11, source="manual"
        )
        rate = FxRate.objects.create(
            base="USD", quote="CNY", date=self.mon, rate=7, source="manual"
        )
        # A later posting backdated to the original snapshot must not change frozen units.
        self.order("buy", self.mon)
        self.order("sell", self.tue)
        UserSettings.objects.filter(user=self.user).update(fx_sync_enabled=True)
        as_of = datetime(2026, 12, 12, 10, tzinfo=sources.SHANGHAI)
        with (
            patch.object(sources, "fund_prices") as remote_price,
            patch.object(sources, "usd_cny_rates") as remote_rate,
        ):
            for _ in range(2):
                result = sync_quotes(self.user, as_of=as_of, manual=False)
                snap.refresh_from_db()
                self.assertEqual(
                    (snap.total_market_value, snap.missing_price, snap.missing_fx), (77, 0, 0)
                )
                self.assertEqual(result["price"], {"success": 0, "failed": 0, "failures": []})
                self.assertEqual(result["fx"], {"success": 0, "failed": 0})
            remote_price.assert_not_called()
            remote_rate.assert_not_called()
        mark.refresh_from_db()
        rate.refresh_from_db()
        self.assertEqual(
            (mark.source, rate.source, mark.price, rate.rate), ("manual", "manual", 11, 7)
        )
        status = UserSettings.objects.get(user=self.user)
        self.assertIsNone(status.price_synced_at)
        self.assertIsNone(status.fx_synced_at)

    def test_cold_opening_accepts_only_two_missed_disclosures(self) -> None:
        """Use one eligible earlier NAV at the first sync without failing optional dates."""
        Transaction.objects.filter(user=self.user).update(trade_date=self.fri)
        self.asset.prices.all().delete()
        thu = date(2026, 12, 10)
        for available, misses in [(thu, 0), (self.wed, 0), (self.tue, 1)]:
            with self.subTest(available=available):
                with patch.object(
                    sources,
                    "fund_prices",
                    side_effect=lambda _a, _k, dates, available=available: (
                        {available: Decimal("2.0081")} if available in dates else {}
                    ),
                ) as pull:
                    result = sync_quotes(
                        self.user, as_of=datetime(2026, 12, 11, 23, 50, tzinfo=sources.SHANGHAI)
                    )
                self.assertEqual(pull.call_args_list[-1].args[-1], {self.wed, thu})
                self.assertEqual(
                    [f["date"] for f in result["price"]["failures"]],  # type: ignore[index]
                    [str(self.fri)],
                )
                rows, totals = calculate_positions(self.user, self.fri)
                self.assertEqual(totals.missing_price, misses)
                self.assertEqual(rows[0].price_date, None if misses else str(available))
                self.assertEqual(totals.market_value, 0 if misses else Decimal("2.01"))
                if misses:
                    settle_day(self.user, self.fri)
                    with patch.object(sources, "fund_prices", return_value={}) as retry:
                        after_settlement = sync_quotes(
                            self.user, as_of=datetime(2026, 12, 11, 23, 55, tzinfo=sources.SHANGHAI)
                        )
                    retry.assert_called_once_with(self.asset, "nav", {self.wed, thu, self.fri})
                    self.assertEqual(after_settlement["price"], result["price"])
                self.asset.prices.all().delete()

    def test_sold_position_keeps_each_independent_snapshot_date(self) -> None:
        """Two frozen valuations retain their own obligations when every alternative is absent."""
        self.asset.prices.all().delete()
        settle_day(self.user, self.tue)
        settle_day(self.user, self.wed)
        self.order("sell", self.fri)
        with patch.object(sources, "fund_prices", return_value={}):
            result = sync_quotes(
                self.user, as_of=datetime(2026, 12, 12, 12, tzinfo=sources.SHANGHAI)
            )
        self.assertEqual(
            [f["date"] for f in result["price"]["failures"]],  # type: ignore[index]
            [str(self.tue), str(self.wed)],
        )

    def test_opening_gap_remains_actionable_until_disclosure(self) -> None:
        """An empty or offline source keeps the same overdue date until the next deadline."""
        Transaction.objects.filter(user=self.user).update(trade_date=self.fri)
        self.asset.prices.all().delete()
        rule = AssetRule.objects.create(
            asset=self.asset,
            effective_from=date(2026, 12, 1),
            announcement="净值公告",
            nav_calendar="CN",
        )
        hours = [(14, 59), (19, 0), (23, 50)]
        thu = date(2026, 12, 10)
        for market, lag, due, usable in [
            ("CN", 0, [thu, thu, self.fri], self.wed),
            ("CN", 2, [self.tue, self.tue, self.wed], self.mon),
            ("CN_US", 2, [self.tue, self.tue, self.tue], self.mon),
        ]:
            rule.nav_calendar, rule.nav_lag_days = market, lag
            rule.save()
            for existing in (None, date(2026, 12, 3), usable):
                self.asset.prices.all().delete()
                if existing:
                    AssetPrice.objects.create(asset=self.asset, kind="nav", date=existing, price=11)
                for offline in (False, True):
                    for (hour, minute), last_due in zip(hours, due, strict=True):
                        with self.subTest(
                            market=market, lag=lag, existing=existing, offline=offline, hour=hour
                        ):
                            error = sources.QuoteSourceError("来源断流") if offline else None
                            clock = datetime(2026, 12, 11, hour, minute, tzinfo=sources.SHANGHAI)
                            with patch.object(
                                sources, "fund_prices", return_value={}, side_effect=error
                            ):
                                result = sync_quotes(self.user, as_of=clock)
                            expected = (
                                [str(last_due)]
                                if existing != usable or last_due == self.fri
                                else []
                            )
                            failures = result["price"]["failures"]  # type: ignore[index]
                            self.assertEqual([f["date"] for f in failures], expected)
                            self.assertEqual(
                                UserSettings.objects.get(user=self.user).last_sync_failures,
                                failures,
                            )
                            self.assertEqual(
                                calculate_positions(self.user, self.fri, as_of=clock)[
                                    1
                                ].missing_price,
                                int(existing != usable),
                            )

    def test_optional_prior_mark_covers_opening_on_arrival(self) -> None:
        """The same sync can fill the opening with a second-choice NAV before today's deadline."""
        Transaction.objects.filter(user=self.user).update(trade_date=self.fri)
        self.asset.prices.all().delete()
        with patch.object(
            sources,
            "fund_prices",
            side_effect=lambda _asset, _kind, days: (
                {self.wed: Decimal(11)} if self.wed in days else {}
            ),
        ):
            result = sync_quotes(
                self.user, as_of=datetime(2026, 12, 11, 19, tzinfo=sources.SHANGHAI)
            )
        self.assertEqual(result["price"], {"success": 1, "failed": 0, "failures": []})
        rows, _ = calculate_positions(self.user, self.fri)
        self.assertEqual(rows[0].price_date, str(self.wed))
        # An explicitly settled same-day snapshot indexes both missing dates.
        # Replaying the intraday request must still honor the usable stored mark.
        settle_day(self.user, self.fri)
        with patch.object(sources, "fund_prices", return_value={}):
            for hour, minute in ((14, 59), (19, 0)):
                retry = sync_quotes(
                    self.user, as_of=datetime(2026, 12, 11, hour, minute, tzinfo=sources.SHANGHAI)
                )
                self.assertEqual(retry["price"], {"success": 0, "failed": 0, "failures": []})

    def test_third_miss_uses_one_clock_in_sync_positions_and_summary(self) -> None:
        """The oldest usable observation at 19:00 expires only at its third actual deadline."""
        self.client.force_login(self.user)
        Transaction.objects.filter(user=self.user).update(trade_date=self.fri)
        rule = AssetRule.objects.create(
            asset=self.asset, effective_from=date(2026, 12, 1), announcement="开放日"
        )
        friday_end = datetime(2026, 12, 11, 23, 50, tzinfo=sources.SHANGHAI)
        ny_close = datetime(2026, 12, 12, 5, tzinfo=sources.SHANGHAI)
        for market, lag, prior, expires, missing_day in [
            ("CN", 0, self.tue, friday_end, self.fri),
            ("CN", 2, date(2026, 12, 4), friday_end, self.wed),
            ("CN_US", 2, date(2026, 12, 4), ny_close, self.wed),
        ]:
            rule.nav_calendar, rule.nav_lag_days = market, lag
            rule.save()
            for preloaded in (False, True):
                self.asset.prices.all().delete()
                if preloaded:
                    AssetPrice.objects.create(
                        asset=self.asset, kind="nav", date=prior, price="2.0603", source="manual"
                    )
                times = [datetime(2026, 12, 11, 19, tzinfo=sources.SHANGHAI), friday_end]
                if expires == ny_close:
                    times.extend((ny_close - timedelta(minutes=1), ny_close))
                for clock in times:
                    with self.subTest(market=market, lag=lag, preloaded=preloaded, clock=clock):
                        with (
                            patch("portfolio.quotes.sync.timezone.now", return_value=clock),
                            patch.object(
                                sources,
                                "fund_prices",
                                side_effect=lambda _a, _k, days, prior=prior: (
                                    {prior: Decimal("2.0603")} if prior in days else {}
                                ),
                            ),
                        ):
                            result = self.client.post(reverse("portfolio:asset-sync")).json()[
                                "price"
                            ]
                            positions = self.client.get(reverse("portfolio:position-list")).json()
                            summary = self.client.get(reverse("portfolio:summary")).json()
                            if expires == ny_close:
                                settle_day(self.user, self.fri, force=True)
                                frozen = DailySnapshot.objects.get(user=self.user, date=self.fri)
                                self.assertEqual(
                                    (frozen.total_market_value, frozen.missing_price),
                                    (Decimal("2.06"), 0),
                                )
                        expired = clock >= expires
                        self.assertEqual(
                            [f["date"] for f in result["failures"]],
                            [str(missing_day)] if expired else [],
                        )
                        self.assertEqual(positions["totals"]["missing_price"], int(expired))
                        self.assertEqual(summary["price_missing"], int(expired))
                        self.assertEqual(
                            positions["results"][0]["price_date"], None if expired else str(prior)
                        )
                        self.assertEqual(
                            summary["total_market_value"], "0.00" if expired else "2.06"
                        )

    def test_early_daily_settlement_does_not_freeze_intraday_grace(self) -> None:
        """A daily snapshot keeps the closing value while current views honor the live time."""
        Transaction.objects.filter(user=self.user).update(trade_date=self.fri)
        self.asset.prices.update(date=self.tue)
        self.client.force_login(self.user)
        for hour, minute, expired in ((19, 0, False), (23, 50, True)):
            clock = datetime(2026, 12, 11, hour, minute, tzinfo=sources.SHANGHAI)
            with (
                patch("portfolio.quotes.sync.timezone.now", return_value=clock),
                patch.object(sources, "fund_prices", return_value={}),
            ):
                settle_day(self.user, self.fri)
                result = self.client.post(reverse("portfolio:asset-sync")).json()["price"]
                summary = self.client.get(reverse("portfolio:summary")).json()
            snapshot = DailySnapshot.objects.get(user=self.user)
            self.assertEqual(snapshot.missing_price, 1)
            self.assertEqual(snapshot.total_market_value, 0)
            self.assertEqual(summary["price_missing"], int(expired))
            self.assertEqual(result["failed"], int(expired))
            self.assertEqual(
                [f["date"] for f in result["failures"]], [str(self.fri)] if expired else []
            )

    def test_historical_opening_backfill_matches_replay_after_new_york_close(self) -> None:
        """A skipped Friday opening keeps Friday's cutoff even in Saturday's frozen return."""
        Transaction.objects.filter(user=self.user).update(
            trade_date=self.fri, type="opening_balance"
        )
        self.asset.prices.all().delete()
        AssetRule.objects.create(
            asset=self.asset,
            effective_from=date(2026, 12, 1),
            announcement="联合开放日",
            nav_calendar="CN_US",
            nav_lag_days=2,
        )
        sat = date(2026, 12, 12)
        clock = datetime(2026, 12, 12, 5, tzinfo=sources.SHANGHAI)
        last = date(2026, 12, 4)
        with patch.object(
            sources,
            "fund_prices",
            side_effect=lambda _asset, _kind, days: (
                {last: Decimal("2.0603")} if last in days else {}
            ),
        ):
            result = sync_quotes(self.user, as_of=clock)
        self.assertEqual([f["date"] for f in result["price"]["failures"]], [str(self.wed)])  # type: ignore[index]
        self.assertTrue(self.asset.prices.filter(date=last).exists())
        settle_day(self.user, date(2026, 12, 10))
        settle_day(self.user, sat)
        snapshot = DailySnapshot.objects.get(user=self.user, date=sat)
        self.assertEqual(snapshot.missing_price, 1)
        assert snapshot.return_inputs is not None
        self.assertEqual(snapshot.return_inputs[str(self.fri)]["openings"][0]["price"], "2.0603")
        store_quotes(
            prices=[
                AssetPrice(asset=self.asset, kind="nav", date=self.wed, price=Decimal("2.0727"))
            ]
        )
        snapshot.refresh_from_db()
        self.assertEqual(
            (snapshot.missing_price, snapshot.total_market_value), (0, Decimal("2.07"))
        )
        assert snapshot.return_inputs is not None
        self.assertEqual(snapshot.return_inputs[str(self.fri)]["openings"][0]["price"], "2.0727")
        self.assertEqual(
            calculate_positions(self.user, self.fri)[1].opening_market_value, Decimal("2.07")
        )
        # A subsequently published Friday observation belongs to that opening, too.
        store_quotes(
            prices=[
                AssetPrice(asset=self.asset, kind="nav", date=self.fri, price=Decimal("2.1000"))
            ]
        )
        snapshot.refresh_from_db()
        assert snapshot.return_inputs is not None
        self.assertEqual(snapshot.return_inputs[str(self.fri)]["openings"][0]["price"], "2.1000")
        repaired = (
            snapshot.total_market_value,
            snapshot.missing_price,
            snapshot.daily_gain,
            snapshot.daily_gain_reason,
            snapshot.valuation_inputs,
            snapshot.return_inputs,
        )
        settle_day(self.user, sat, force=True)
        snapshot.refresh_from_db()
        self.assertEqual(
            (
                snapshot.total_market_value,
                snapshot.missing_price,
                snapshot.daily_gain,
                snapshot.daily_gain_reason,
                snapshot.valuation_inputs,
                snapshot.return_inputs,
            ),
            repaired,
        )

    def test_historical_joint_sessions_determine_t_plus_two_requests(self) -> None:
        """Only the sessions open under the rule in force count toward a NAV's deadline."""
        self.asset.prices.all().delete()
        AssetRule.objects.create(
            asset=self.asset,
            effective_from=date(2019, 1, 1),
            announcement="中美联合开放日",
            nav_calendar="CN_US",
            nav_lag_days=2,
        )
        self.client.force_login(self.user)
        for start, cutoff, expected in [
            (date(2021, 6, 16), date(2021, 6, 24), [16, 17, 18, 21]),
            (date(2022, 6, 16), date(2022, 6, 24), [16, 17, 21]),
            (date(2024, 2, 6), date(2024, 2, 21), [6, 7]),
            (date(2024, 2, 6), date(2024, 2, 23), [6, 7, 8, 20]),
            (date(2025, 1, 6), date(2025, 1, 10), [6]),
            (date(2025, 1, 6), date(2025, 1, 14), [6, 7, 8]),
        ]:
            with self.subTest(cutoff=cutoff):
                Transaction.objects.filter(user=self.user).update(trade_date=start)
                days = {start.replace(day=d) for d in expected}
                instant = datetime.combine(cutoff, time(8), tzinfo=sources.SHANGHAI)
                values = dict.fromkeys(days, Decimal(2))
                with (
                    patch("django.utils.timezone.now", return_value=instant),
                    patch.object(sources, "fund_prices", return_value=values) as fetch,
                ):
                    response = self.client.post(reverse("portfolio:asset-sync"))
                self.assertEqual(response.status_code, 200)
                self.assertEqual(
                    response.json()["price"], {"success": 1, "failed": 0, "failures": []}
                )
                fetch.assert_called_once_with(self.asset, "nav", days)
                self.assertSetEqual(set(self.asset.prices.values_list("date", flat=True)), days)
                self.asset.prices.all().delete()

    def test_listed_fund_skips_mainland_spring_festival(self) -> None:
        """Both unit NAV and close resume on Monday following the exchange holiday."""
        before, after = date(2024, 2, 8), date(2024, 2, 19)
        self.asset.is_listed = True
        self.asset.save(update_fields=["is_listed"])
        self.asset.prices.all().delete()
        Transaction.objects.filter(user=self.user).update(venue="exchange", trade_date=before)
        self.client.force_login(self.user)
        as_of = datetime.combine(after, time(23, 55), tzinfo=sources.SHANGHAI)
        marks = {before: Decimal(3), after: Decimal(4)}
        with (
            patch("django.utils.timezone.now", return_value=as_of),
            patch.object(sources, "fund_prices", return_value=marks) as fetch,
        ):
            first = self.client.post(reverse("portfolio:asset-sync")).json()["price"]
            self.assertEqual(first, {"success": 1, "failed": 0, "failures": []})
            self.assertCountEqual(
                [call.args for call in fetch.call_args_list],
                [(self.asset, kind, {before, after}) for kind in ("nav", "close")],
            )
            fetch.reset_mock()
            second = self.client.post(reverse("portfolio:asset-sync")).json()["price"]
            self.assertEqual(second, {"success": 0, "failed": 0, "failures": []})
            fetch.assert_not_called()

    def test_thanksgiving_early_close_releases_joint_calendar_nav(self) -> None:
        """One minute advances the live T+2 obligation while Friday's cutoff stays fixed."""
        previous, tuesday, friday = (date(2026, 11, day) for day in (19, 24, 27))
        Transaction.objects.filter(user=self.user).update(trade_date=previous)
        self.asset.prices.update(date=previous, price=2)
        AssetRule.objects.create(
            asset=self.asset,
            effective_from=previous,
            announcement="中美联合开放日",
            nav_calendar="CN_US",
            nav_lag_days=2,
        )
        self.client.force_login(self.user)
        close = datetime(2026, 11, 28, 2, tzinfo=sources.SHANGHAI)
        for instant, reached in [(close - timedelta(minutes=1), False), (close, True)]:
            with (
                patch("django.utils.timezone.now", return_value=instant),
                patch.object(
                    sources,
                    "fund_prices",
                    side_effect=lambda _a, _k, days: (
                        {tuesday: Decimal("2.2")} if tuesday in days else {}
                    ),
                ) as fetch,
            ):
                self.assertEqual(calculate_positions(self.user)[1].missing_price, int(reached))
                settle_day(self.user, friday, force=True)
                snap = DailySnapshot.objects.get(user=self.user, date=friday)
                self.assertEqual((snap.total_market_value, snap.missing_price), (Decimal(2), 0))
                self.client.post(reverse("portfolio:asset-sync"))
                self.assertEqual(
                    any(tuesday in call.args[2] for call in fetch.call_args_list), reached
                )
                self.assertEqual(self.asset.prices.filter(date=tuesday).exists(), reached)
                self.assertEqual(calculate_positions(self.user)[1].missing_price, 0)
        snap.refresh_from_db()
        self.assertEqual(snap.total_market_value, Decimal("2.20"))

    def test_weekend_reopening_uses_its_own_disclosure_calendar(self) -> None:
        """A US holiday and a two-session NAV lag shift the opening's fallback window."""
        start, closed, reopened = (date(2026, 11, d) for d in (20, 23, 28))
        Transaction.objects.filter(user=self.user).update(trade_date=start)
        self.asset.prices.update(date=start)
        self.order("sell", closed)
        self.order("buy", reopened)
        wed, thu = date(2026, 11, 25), date(2026, 11, 26)
        now = datetime(2026, 11, 28, 12, tzinfo=sources.SHANGHAI)
        rule = AssetRule.objects.create(
            asset=self.asset, effective_from=start, announcement="Holiday sample", nav_lag_days=0
        )
        sample = {closed: Decimal(7), wed: Decimal(9), thu: Decimal(10)}
        for market, lag, expected in [("CN", 0, thu), ("US", 0, wed), ("CN_US", 2, closed)]:
            with self.subTest(market=market):
                rule.nav_calendar, rule.nav_lag_days = market, lag
                rule.save()
                # Thanksgiving (Thu) is open only in CN. For the T+2 joint
                # calendar, Friday's newest due price is Tuesday's, here missing.

                with patch.object(
                    sources,
                    "fund_prices",
                    side_effect=lambda _a, _k, days: {d: sample[d] for d in days if d in sample},
                ):
                    sync_quotes(self.user, as_of=now)
                rows, totals = calculate_positions(self.user, reopened)
                self.assertEqual(
                    (rows[0].price_date, totals.market_value), (str(expected), sample[expected])
                )
                self.asset.prices.exclude(date=start).delete()
