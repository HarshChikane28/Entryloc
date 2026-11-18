"""Voucher numbers (Harsh, 2026-11-16: the CA chooses how vouchers are numbered; "next free number" first).

Found on a real TallyPrime the same day: a company whose voucher type uses Manual numbering with "Prevent duplicates"
refuses a voucher that has no number, with only "1 exception" and no message. So the product must number vouchers
itself whenever Tally doesn't.

Choices, per client (company setting `voucher_numbering`):
- "next_free" (built): for each voucher type Tally numbers by hand, each voucher gets the next number after the
  highest plain number already used in that type, in the real books and in the copy. Automatic types are left for
  Tally to number.
- "batch_pattern" (built 2026-11-17): each voucher of a Manual-numbered type gets "EL/<batch>/<line>", e.g. "EL/12/3"
  for line 3 of batch 12 ("EL" for Entryloc). The CA can find every entry the product made, and which statement line
  it came from, from the number alone. Numbers are still checked against both companies before the copy post and
  against the real books before the live post. Automatic types are left for Tally to number, as with next_free.
"""
from __future__ import annotations

from typing import Iterable

CHOICES = {"next_free": "Next free number in each voucher type's series",
           "batch_pattern": "Batch pattern, e.g. EL/12/3 (batch 12, line 3)"}
BUILT = {"next_free", "batch_pattern"}
PREFIX = "EL"


def batch_pattern(batch_id: int, line_no: int) -> str:
    return f"{PREFIX}/{batch_id}/{line_no}"


def next_free(used: Iterable[str], count: int) -> list[str]:
    """`count` numbers after the highest plain number in `used`. Numbers with letters (e.g. 'CHQ-7', 'STEP1-1') are
    left alone; they can't clash with plain numbers."""
    plain = [int(n.strip()) for n in used if n and n.strip().isdigit()]
    start = max(plain, default=0) + 1
    return [str(start + i) for i in range(count)]


def settings_differ(copy: dict, real: dict, types: Iterable[str]) -> list[str]:
    """The copy company must number vouchers like the real books, or a post that works in the copy can fail in the
    real books (2026-11-16). Returns one problem per voucher type whose settings differ."""
    problems = []
    for vt in sorted(set(types)):
        a, b = copy.get(vt), real.get(vt)
        if a is None or b is None:
            problems.append(f"voucher type {vt!r} is missing in {'the copy' if a is None else 'the real books'}")
        elif (a["method"], a["prevent_duplicates"]) != (b["method"], b["prevent_duplicates"]):
            problems.append(
                f"{vt}: the copy uses {a['method']} numbering with prevent duplicates {'Yes' if a['prevent_duplicates'] else 'No'}, "
                f"the real books {b['method']} with {'Yes' if b['prevent_duplicates'] else 'No'}. Make the copy match "
                f"(Alt+G → Voucher Type → Alter → {vt}).")
    return problems
