"""Precision checks for calculated values before the database can truncate or overflow them."""

from decimal import Decimal

from django.core.exceptions import ValidationError
from django.core.validators import DecimalValidator

from core.errors import InvalidInputError
from transactions.domain.ledger import ZERO

UNIT = Decimal("0.0001")
PRICE = Decimal("0.0001")


def checked_decimal(
    value: Decimal, *, digits: int = 18, places: int = 2, minimum: Decimal | None = ZERO
) -> Decimal:
    """Check derived cash, fee or share totals against their storage precision."""
    try:
        DecimalValidator(digits, places)(value)
    except ValidationError as exc:
        raise InvalidInputError("计算结果超出可记录的精度或金额范围") from exc
    if minimum is not None and value < minimum:
        raise InvalidInputError(f"计算结果不能小于 {minimum}")
    return value.quantize(Decimal(1).scaleb(-places))
