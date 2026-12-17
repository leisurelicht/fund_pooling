"""场外申购预计确认日，按平台有效申请日当天生效的产品公告计算。"""

from collections.abc import Sequence
from datetime import date, datetime
from typing import Any

from django.utils import timezone

from core.errors import InvalidInputError
from market_data.calendar import ONE_DAY, SHANGHAI, Calendar
from market_data.models import Asset, AssetRule
from transactions.models import Transaction


def starts_pending(venue: str, kind: str) -> bool:
    """Only OTC purchases and redemptions start as unfilled applications."""
    return venue == Transaction.Venue.OTC and kind in (Transaction.Type.BUY, Transaction.Type.SELL)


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


def effective_date_from_submission(
    asset: Asset, submitted: datetime, *, scheduled: bool = False
) -> date | None:
    """Resolve a Beijing submission against the notice in force when it was made."""
    local = submitted.astimezone(SHANGHAI)
    day = local.date()
    versions = list(asset.rules.all())
    rule = asset.rules_on(day, versions)
    calendar = Calendar()
    if calendar.is_open(rule.open_calendar, day):
        if rule.cutoff_time is None:
            # 正常开放日的自动扣款默认当日受理。手工录入缺少截止时间时仍需核对平台。
            return day if scheduled else None
        if local.time() < rule.cutoff_time:
            return day
    while day < date.max:
        day += ONE_DAY
        if calendar.is_open(asset.rules_on(day, versions).open_calendar, day):
            return day
    return None


def checked_day(data: dict[str, Any], field: str, earliest: date) -> date:
    """Require the dated platform outcome to fall within its permissible history."""
    day: date | None = data.get(field)
    if day is None or not earliest <= day <= timezone.localdate():
        raise InvalidInputError({field: f"请填写 {earliest} 至今天之间的平台日期"})
    return day
