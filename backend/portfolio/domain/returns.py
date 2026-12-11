"""Money-weighted return from dated investor cash flows (XIRR, expressed as a percent)."""

from collections import defaultdict
from datetime import date
from decimal import Decimal, localcontext
from math import exp, fsum

from portfolio.domain.ledger import CENT, ZERO, Ledger
from portfolio.domain.position import PositionRow


def ledger_return(ledger: Ledger, positions: list[PositionRow]) -> Decimal | None:
    """Combine channels before rounding each asset/venue mark, as on the overview."""
    values: dict[tuple[int, str], Decimal] = defaultdict(Decimal)
    for row in positions:
        if row.unrounded_market_value is None:
            return None
        values[row.asset_id, row.venue] += row.unrounded_market_value
    holdings = sum((value.quantize(CENT) for value in values.values()), ZERO)
    return annualized_return(ledger.investor_flows, ledger.day, holdings + ledger.in_transit)


def annualized_return(
    flows: dict[date, Decimal], day: date, closing_value: Decimal
) -> Decimal | None:
    """Find the annual rate which discounts the investor's dated cash flows to zero."""
    amounts = dict(flows)
    amounts[day] = amounts.get(day, Decimal(0)) + closing_value
    samples = sorted((d, float(a)) for d, a in amounts.items() if a)
    if not samples or not any(a < 0 for _, a in samples) or not any(a > 0 for _, a in samples):
        return None

    start, end = samples[0][0], samples[-1][0]
    years = [((d - start).days / 365, (end - d).days / 365, a) for d, a in samples]

    def npv(log_rate: float) -> float:
        # For a negative rate shift all exponents by the same constant to avoid overflow.
        return fsum(
            a * exp(-log_rate * elapsed if log_rate >= 0 else log_rate * left)
            for elapsed, left, a in years
        )

    # Solve in log(1 + rate) so that losses down to -100% have a valid domain.
    low, high = -1.0, 1.0
    for _ in range(12):
        low_value, high_value = npv(low), npv(high)
        if low_value == 0:
            high = low
            break
        if high_value == 0:
            low = high
            break
        if (low_value < 0) != (high_value < 0):
            break
        low *= 2
        high *= 2
    else:
        return None
    for _ in range(100):
        middle = (low + high) / 2
        if middle in (low, high):
            break
        value = npv(middle)
        if value == 0:
            low = high = middle
            break
        if (value < 0) == (low_value < 0):
            low = middle
        else:
            high = middle
    with localcontext() as ctx:
        # Very short holding periods can produce large positive annualized percentages.
        log_return = Decimal(str((low + high) / 2))
        ctx.prec = max(28, int(log_return) + 8)
        return ((log_return.exp() - 1) * 100).quantize(Decimal("0.0001"))
