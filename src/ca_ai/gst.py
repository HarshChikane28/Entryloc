"""GST helpers: GSTIN checks and tax splits, in exact decimal arithmetic."""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

from .money import PAISA, to_money

_CHARS = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ"
_FORMAT = re.compile(r"^[0-9]{2}[A-Z]{5}[0-9]{4}[A-Z][1-9A-Z]Z[0-9A-Z]$")
_PAN_HOLDER_TYPES = set("ABCFGHJLPT")  # 4th character of a PAN: company, person, firm, HUF, trust, ...
ZERO = Decimal("0.00")

STATE_CODES = {
    "01": "Jammu and Kashmir", "02": "Himachal Pradesh", "03": "Punjab", "04": "Chandigarh",
    "05": "Uttarakhand", "06": "Haryana", "07": "Delhi", "08": "Rajasthan", "09": "Uttar Pradesh",
    "10": "Bihar", "11": "Sikkim", "12": "Arunachal Pradesh", "13": "Nagaland", "14": "Manipur",
    "15": "Mizoram", "16": "Tripura", "17": "Meghalaya", "18": "Assam", "19": "West Bengal",
    "20": "Jharkhand", "21": "Odisha", "22": "Chhattisgarh", "23": "Madhya Pradesh", "24": "Gujarat",
    "25": "Daman and Diu (old code)", "26": "Dadra and Nagar Haveli and Daman and Diu",
    "27": "Maharashtra", "28": "Andhra Pradesh (old code)", "29": "Karnataka", "30": "Goa",
    "31": "Lakshadweep", "32": "Kerala", "33": "Tamil Nadu", "34": "Puducherry",
    "35": "Andaman and Nicobar Islands", "36": "Telangana", "37": "Andhra Pradesh", "38": "Ladakh",
    "97": "Other Territory", "99": "Centre Jurisdiction",
}


def gstin_check_char(first14: str) -> str:
    """The GSTIN check character: a mod-36 checksum over the first 14 characters."""
    total, factor = 0, 1
    for ch in first14.upper():
        product = factor * _CHARS.index(ch)
        total += product // 36 + product % 36
        factor = 3 - factor  # alternates 1, 2, 1, 2, ...
    return _CHARS[(36 - total % 36) % 36]


@dataclass
class GstinCheck:
    gstin: str
    valid: bool
    problems: list[str] = field(default_factory=list)
    state_code: str | None = None
    state: str | None = None
    pan: str | None = None


def check_gstin(gstin: str) -> GstinCheck:
    g = "".join((gstin or "").split()).upper()
    result = GstinCheck(gstin=g, valid=False)
    if not _FORMAT.match(g):
        result.problems.append("not in the usual GSTIN format: 2-digit state code, 10-character PAN, "
                               "entity number, Z, check character")
        return result
    result.state_code, result.pan = g[:2], g[2:12]
    result.state = STATE_CODES.get(g[:2])
    if result.state is None:
        result.problems.append(f"unknown state code {g[:2]}")
    if g[5] not in _PAN_HOLDER_TYPES:
        result.problems.append(f"PAN holder type {g[5]!r} isn't a valid PAN category")
    expected = gstin_check_char(g[:14])
    if g[14] != expected:
        result.problems.append(f"check character is {g[14]}, but the first 14 characters give {expected} (likely a typo)")
    result.valid = not result.problems
    return result


def _rate(rate: object) -> Decimal:
    try:
        r = Decimal(str(rate).strip().rstrip("%").strip())
    except InvalidOperation:
        raise ValueError(f"not a GST rate: {rate!r}") from None
    if not r.is_finite() or r < 0 or r > 100:
        raise ValueError(f"GST rate {rate!r} is out of range")
    return r


def split_inclusive(total: object, rate: object) -> tuple[Decimal, Decimal]:
    """Split a GST-inclusive amount into (taxable value, GST)."""
    gross = to_money(total)
    taxable = (gross * 100 / (100 + _rate(rate))).quantize(PAISA, rounding=ROUND_HALF_UP)
    return taxable, gross - taxable


@dataclass
class TaxSplit:
    taxable_value: Decimal
    cgst: Decimal
    sgst: Decimal
    igst: Decimal

    @property
    def total_tax(self) -> Decimal:
        return self.cgst + self.sgst + self.igst

    @property
    def invoice_total(self) -> Decimal:
        return self.taxable_value + self.total_tax


def tax_on(taxable: object, rate: object, intra_state: bool) -> TaxSplit:
    """GST on a taxable value: CGST + SGST within a state, IGST between states."""
    base, r = to_money(taxable), _rate(rate)
    if intra_state:
        half = (base * r / 200).quantize(PAISA, rounding=ROUND_HALF_UP)
        return TaxSplit(base, half, half, ZERO)
    return TaxSplit(base, ZERO, ZERO, (base * r / 100).quantize(PAISA, rounding=ROUND_HALF_UP))


def is_intra_state(supplier_gstin: str, place_of_supply_code: str) -> bool:
    """Same state code for the supplier and the place of supply → CGST + SGST; otherwise IGST."""
    return supplier_gstin.strip()[:2] == place_of_supply_code.strip()[:2]


def check_invoice_math(taxable: object, cgst: object, sgst: object, igst: object, total: object,
                       round_off_limit: str = "1.00") -> list[str]:
    """Problems with an invoice's tax arithmetic (an empty list means it adds up)."""
    t, c, s, i, tot = (to_money(x) for x in (taxable, cgst, sgst, igst, total))
    problems = []
    if (c or s) and i:
        problems.append("both CGST/SGST and IGST are charged; an invoice has one or the other")
    if c != s:
        problems.append(f"CGST {c} and SGST {s} should be equal")
    difference = tot - (t + c + s + i)
    if abs(difference) > to_money(round_off_limit):
        problems.append(f"total {tot} doesn't equal taxable value + tax ({t + c + s + i}); difference {difference}")
    return problems
