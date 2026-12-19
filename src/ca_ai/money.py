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


# ---- amounts as ledgers and general-ledger exports write them (any currency)
_ANY_CURRENCY = re.compile(r"(?i)₹|£|\$|€|\brs\.?|\binr\.?|\bgbp\b|\busd\b|\beur\b")
_EUROPEAN = re.compile(r",\d{1,2}$")
MAX_AMOUNT = Decimal(10) ** 20  # anything bigger is a typo or an attack, and Decimal can no longer round it to the penny


def parse_amount_checked(value: object) -> tuple[Decimal, bool]:
    """Parse an amount to the penny/paisa. Returns (amount, was_rounded): was_rounded is True when the figure had more
    than 2 decimals (rounded half-up). Accepts £ $ € ₹ GBP USD EUR INR Rs, '(1,234.50)', '1,234.50-' and Indian grouping.
    A European figure such as '1.234,56' is refused (ValueError), never silently misread."""
    if isinstance(value, bool):
        raise ValueError("not an amount: a yes/no value")
    if isinstance(value, Decimal):
        exact = value
    elif isinstance(value, int):
        exact = Decimal(value)
    elif isinstance(value, float):
        exact = Decimal(repr(value)).quantize(Decimal("0.000001"), rounding=ROUND_HALF_UP)  # drop float noise
    else:
        text = str(value if value is not None else "").replace("\xa0", " ").strip()
        negative = False
        if text.startswith("(") and text.endswith(")"):
            negative, text = True, text[1:-1]
        text = _ANY_CURRENCY.sub("", text).replace(" ", "").replace(" ", "")
        if _EUROPEAN.search(text):
            raise ValueError(f"not an amount: {value!r} looks like a European number format (comma as the decimal "
                             "point); use 1234.56 or 1,234.56")
        text = text.replace(",", "")
        if text.endswith("-"):
            negative, text = not negative, text[:-1]
        if text.startswith("-"):
            negative, text = not negative, text[1:]
        elif text.startswith("+"):
            text = text[1:]
        try:
            exact = Decimal(text)
        except InvalidOperation:
            raise ValueError(f"not an amount: {value!r}") from None
        if negative:
            exact = -exact
    if not exact.is_finite():
        raise ValueError(f"not an amount: {value!r}")
    if abs(exact) >= MAX_AMOUNT:
        raise ValueError("not a usable amount: it is larger than 100,000,000,000,000,000,000")
    rounded = exact.quantize(PAISA, rounding=ROUND_HALF_UP)
    if rounded == 0:
        rounded = Decimal("0.00")  # never a negative zero
    return rounded, rounded != exact


def parse_amount(value: object) -> Decimal:
    """to_money for any currency: £ $ € ₹ as well as Rs/INR."""
    return parse_amount_checked(value)[0]
