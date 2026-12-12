"""场外申购预计确认日，按平台有效申请日当天生效的产品公告计算。"""

from collections.abc import Sequence
from datetime import date

from portfolio.domain.valuation import ONE_DAY, Calendar
from portfolio.models import Asset, AssetRule


def expected_confirm_date(
    asset: Asset, application_date: date | None, versions: Sequence[AssetRule] | None = None
) -> date | None:
    """从 T 起向后数公告规定的开放日。只有扣款日时，预计确认日仍未知。"""
    if application_date is None:
        return None
    rule = asset.rules_on(application_date, versions)
    day = application_date
    remaining = rule.confirmation_days
    calendar = Calendar()
    while remaining:
        if day == date.max:
            return None
        day += ONE_DAY
        if calendar.is_open(rule.open_calendar, day):
            remaining -= 1
    return day
