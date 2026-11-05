"""Exact money. Rupee amounts are Decimal, never float: tax maths is done in code, not by the model."""
from __future__ import annotations

import re
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

PAISA = Decimal("0.01")
_CURRENCY = re.compile(r"(?i)₹|\brs\.?|\binr\.?")


def to_money(value: object) -> Decimal:
    """Parse an amount the way Indian statements and invoices write it, rounded to the paisa.

    Accepts '1,18,000.00', '₹ 4,320', 'Rs. 17.70', 'INR 799', and '(250.00)' or '250.00-' for negatives.
    """
    if isinstance(value, bool):
        raise ValueError("not an amount: a yes/no value")
    if isinstance(value, Decimal):
        amount = value
    elif isinstance(value, int):
        amount = Decimal(value)
    elif isinstance(value, float):
        amount = Decimal(repr(value))
    else:
        text = str(value if value is not None else "").strip()
        negative = False
        if text.startswith("(") and text.endswith(")"):
            negative, text = True, text[1:-1]
        text = _CURRENCY.sub("", text)
        text = text.replace(",", "").replace(" ", "").replace(" ", "")
        if text.endswith("-"):  # some banks print 250.00-
            negative, text = not negative, text[:-1]
        if text.startswith("-"):
            negative, text = not negative, text[1:]
        elif text.startswith("+"):
            text = text[1:]
        try:
            amount = Decimal(text)
        except InvalidOperation:
            raise ValueError(f"not an amount: {value!r}") from None
        if negative:
            amount = -amount
    if not amount.is_finite():
        raise ValueError(f"not an amount: {value!r}")
    return amount.quantize(PAISA, rounding=ROUND_HALF_UP)


def format_inr(value: object, symbol: bool = False) -> str:
    """Format with Indian digit grouping: 1781520.57 → '17,81,520.57'."""
    amount = to_money(value)
    sign = "-" if amount < 0 else ""
    whole, frac = f"{abs(amount):.2f}".split(".")
    if len(whole) > 3:
        head, groups = whole[:-3], [whole[-3:]]
        while len(head) > 2:
            groups.insert(0, head[-2:])
            head = head[:-2]
        if head:
            groups.insert(0, head)
        whole = ",".join(groups)
    return f"{sign}{'₹' if symbol else ''}{whole}.{frac}"


def round_to(value: object, step: str = "1") -> Decimal:
    """Round half-up to a multiple of `step` ('1' = whole rupees, '10' = tens of rupees).

    Which rounding rule applies to a tax is a legal question for the CA; this only does the arithmetic.
    """
    amount = to_money(value)
    unit = Decimal(step)
    if unit <= 0:
        raise ValueError("step must be positive")
    return ((amount / unit).quantize(Decimal(1), rounding=ROUND_HALF_UP) * unit).quantize(PAISA)
