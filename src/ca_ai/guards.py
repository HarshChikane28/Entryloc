"""Guards that stop an agent from changing what is already in a CA's books. Both found on 2026-11-14 with Tally's
sample files (vault: Tally Knowledge Base → "Found in our own tests"):

1. A voucher whose type and number already exist. TallyPrime refuses it with only "1 exception" and no message.
   The agent must not renumber it (that would be making up data); it holds the voucher for the CA.
2. A ledger that already exists under a different group, or with a different opening balance. Overwriting it
   would silently change the books (Tally's sample files disagree on three parties). The agent leaves the ledger
   as it is and flags it for the CA. Same group and same (or no) opening balance: adding details is fine.

Ledgers the test harness itself could not delete (held by a refused voucher) are not the CA's: the harness lists
them in `lab.harness_leftovers`, and the guards let the agent update those.
"""
from __future__ import annotations

from decimal import Decimal, InvalidOperation


def _key(text: object) -> str:
    return " ".join(str(text if text is not None else "").split()).casefold()


def _amount(text: str) -> tuple[Decimal, str] | None:
    """'15000.00 Cr' -> (15000.00, 'Cr'); '' or zero -> None."""
    parts = (text or "").split()
    if not parts:
        return None
    try:
        value = Decimal(parts[0])
    except InvalidOperation:
        return None
    if value == 0:
        return None
    return value.quantize(Decimal("0.01")), (parts[1] if len(parts) > 1 else "Dr")


def ledger_conflict(existing: dict | None, group: str, opening: tuple[Decimal, str] | None) -> str | None:
    """Why the new ledger can't be written over the existing one, or None when it can.
    existing: {"name", "group", "opening": "15000.00 Cr" or ""} as the company holds it."""
    if not existing:
        return None
    reasons = []
    if _key(existing.get("group")) != _key(group):
        reasons.append(f"it is under {existing.get('group') or 'no group'} in Tally, the file says {group}")
    have = _amount(existing.get("opening", ""))
    if opening is not None and have is not None:
        want = (Decimal(opening[0]).quantize(Decimal("0.01")), opening[1])
        if want != have:
            reasons.append(f"its opening balance is {have[0]} {have[1]} in Tally, the file says {want[0]} {want[1]}")
    return "; ".join(reasons) or None


def voucher_clash(existing: dict[tuple[str, str], str], vtype: str, number: str) -> str | None:
    """existing: {(type, number) casefolded: date} for every voucher in the company."""
    if not _key(number):
        return None
    when = existing.get((_key(vtype), _key(number)))
    if when is None:
        return None
    return f"{vtype} {number} is already in the company (dated {when}); Tally refuses a repeated number"


def remember_voucher(existing: dict[tuple[str, str], str], vtype: str, number: str, when: str) -> None:
    if _key(number):
        existing[(_key(vtype), _key(number))] = when
