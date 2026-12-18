"""Market data source parsing and expected publication days."""

from datetime import date, datetime
from decimal import Decimal
from unittest.mock import patch

from django.test import SimpleTestCase

from market_data.calendar import ecb_reference_day
from market_data.models import Asset
from market_data.providers import sources


class SourceTests(SimpleTestCase):
    """Representative wire payloads contain both usable marks and misleading alternatives."""

    day = date(2026, 12, 9)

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
        self.assertEqual(ecb_reference_day(date(2026, 4, 6)), date(2026, 4, 2))
        self.assertEqual(
            sources.latest_ecb_day(datetime(2026, 12, 11, 22, 59, tzinfo=sources.SHANGHAI)),
            date(2026, 12, 10),
        )
