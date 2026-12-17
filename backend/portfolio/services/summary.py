"""组合总览。持仓、当日涨跌、年化收益都基于本次重放。"""

from datetime import datetime

from django.contrib.auth.models import User

from market_data.calendar import Calendar
from portfolio.domain.position import percentage, sum_asset_amount
from portfolio.services.book import value_book
from snapshots.returns import current_return
from transactions.domain.ledger import CENT


def portfolio_summary(user: User, as_of: datetime) -> dict[str, object]:
    """总成本包含缺少估值的持仓，在途独立计算，行情缺口按资产去重。"""
    book = value_book(user, as_of)
    ledger, rows, totals = book.ledger, book.rows, book.totals
    today = ledger.day
    daily_gain, daily_gain_pct, daily_gain_reason = current_return(user, ledger, totals)
    held_assets = {row.asset_id for row in rows}
    first_buy = min(
        (
            min(event.day, event.order.trade_date)
            for event in ledger.settlements
            if event.order.asset_id in held_assets
            and event.order.type in {"opening_balance", "buy"}
        ),
        default=today,
    )
    calendar = Calendar()
    calendar.is_open("CN", today)
    return {
        "calendar_expired": calendar.expired or totals.calendar_expired,
        "total_market_value": totals.market_value,
        "daily_gain": daily_gain,
        "daily_gain_pct": daily_gain_pct,
        "daily_gain_reason": daily_gain_reason,
        "total_gain": totals.holding_gain + totals.realized_gain,
        "total_gain_pct": percentage(totals.gain_since_open, totals.invested_cost),
        "cost_basis": sum_asset_amount(rows, lambda row: row.remaining_cost),
        "in_transit": ledger.in_transit.quantize(CENT),
        "holding_days": (today - first_buy).days,
        "annualized_return": book.annualized_return,
        "price_as_of": max((r.price_date for r in rows if r.price_date), default=None),
        "fx_as_of": max((r.valuation_fx_date for r in rows if r.valuation_fx_date), default=None),
        "price_missing": len({r.asset_id for r in rows if r.latest_price is None}),
        "fx_missing": len({r.asset_id for r in rows if r.valuation_fx_rate is None}),
    }
