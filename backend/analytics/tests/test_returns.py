"""现金流年化收益的数值边界。"""

from datetime import date, timedelta
from decimal import Decimal

from django.test import SimpleTestCase

from analytics.returns import annualized_return


class AnnualizedReturnExamples(SimpleTestCase):
    """XIRR uses dated investor flows expressed in percentage points."""

    def test_one_year_and_same_day(self) -> None:
        """A 10% gain over 365 days annualizes to 10%; one-day-only flows have no rate."""
        day = date(2025, 1, 1)
        flows = {day: Decimal(-1000)}
        self.assertEqual(annualized_return(flows, day + timedelta(days=365), Decimal(1100)), 10)
        self.assertEqual(annualized_return(flows, day + timedelta(days=365), Decimal(800)), -20)
        self.assertIsNone(annualized_return(flows, day, Decimal(1100)))

    def test_mixed_cash_flows_on_the_last_day(self) -> None:
        """最后一天的实付申购与期末在途抵消，保留原始现金流。"""
        start = date(2025, 1, 1)
        end = date(2026, 1, 1)
        flows = {start: Decimal(-1000), end: Decimal(-500)}
        self.assertEqual(annualized_return(flows, end, Decimal(1600)), Decimal("10.0000"))
        self.assertEqual(flows[end], Decimal(-500))
        self.assertIsNone(annualized_return({}, end, Decimal(0)))
        self.assertIsNone(annualized_return({start: Decimal(10)}, end, Decimal(1)))
