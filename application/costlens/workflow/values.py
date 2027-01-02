"""Checked numbers and periods typed by people; money never uses floats."""
from datetime import date
from decimal import Decimal, InvalidOperation


def number(value):
    try:
        result = Decimal(str(value))
        if not result.is_finite() or result < 0 or result > Decimal('1e24') or result.as_tuple().exponent < -12:
            raise ValueError("Values must be finite and nonnegative.")
        return result
    except InvalidOperation as exc:
        raise ValueError("Enter a decimal value.") from exc


def period(start, end):
    a, b = date.fromisoformat(start), date.fromisoformat(end)
    if not a < b or (b-a).days > 400:
        raise ValueError("Choose an exclusive end date within 400 days of the start.")
    return a, b
