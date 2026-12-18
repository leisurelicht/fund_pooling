"""Validate the complete schedule resulting from a partial edit."""

from typing import Any

from core.errors import InvalidInputError
from sips.domain.cycle import DAYS_PER_WEEK, LAST_MONTHLY_DAY
from sips.models import SIPPlan


def plan_terms(fields: dict[str, Any], current: SIPPlan | None = None) -> dict[str, Any]:
    """Read omitted companion fields from the locked version and clear obsolete end terms."""
    attrs = fields.copy()

    def value(key: str) -> Any:
        return attrs.get(key, getattr(current, key, None))

    if (amount := value("amount")) is not None and amount <= 0:
        raise InvalidInputError({"amount": "定投金额须大于零"})
    if (count := value("end_count")) is not None and count < 1:
        raise InvalidInputError({"end_count": "目标期数至少为 1"})
    frequency = value("frequency")
    if frequency != SIPPlan.Frequency.DAILY:
        limit = LAST_MONTHLY_DAY if frequency == SIPPlan.Frequency.MONTHLY else DAYS_PER_WEEK
        day = value("deduction_day")
        if day is None or not 1 <= day <= limit:
            raise InvalidInputError({"deduction_day": f"扣款日须在 1 至 {limit} 之间"})
    end_type = value("end_type")
    for field, mode in (("end_count", "by_count"), ("end_date", "by_date")):
        if end_type == mode:
            if value(field) is None:
                raise InvalidInputError({field: "请填写所选结束条件"})
        elif attrs.get(field) is not None:
            raise InvalidInputError({field: "与所选结束条件不匹配"})
        else:
            attrs[field] = None
    if end_type == "by_date" and value("end_date") < value("start_date"):
        raise InvalidInputError({"end_date": "截止日不能早于起始日"})
    return attrs
