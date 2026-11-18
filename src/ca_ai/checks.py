"""Checks that run in code before anything is posted to Tally.

Severity: "error" blocks posting to the shadow company and approval; "review" (a CA hasn't looked at the
model's choice yet) blocks approval only; "warning" is shown to the CA but blocks nothing.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from typing import Sequence

from .ledgers import Ledger
from .store import BatchLine
from .vouchers import voucher_for_line


@dataclass
class Check:
    code: str
    severity: str  # error | review | warning
    message: str
    line_no: int | None = None


def financial_year(d: date) -> str:
    start = d.year if d.month >= 4 else d.year - 1
    return f"{start}-{(start + 1) % 100:02d}"


def run_checks(lines: Sequence[BatchLine], ledgers: Sequence[Ledger], bank_ledger: str,
               import_problems: Sequence[str], educational_mode: bool,
               pending_new: Sequence[str] = ()) -> list[Check]:
    """ledgers: the client's list plus approved new ledgers; pending_new: new ledgers still waiting for the CA."""
    by_name = {led.name: led for led in ledgers}
    pending = set(pending_new)
    out = [Check("import", "error", p) for p in import_problems]
    if bank_ledger not in by_name:
        out.append(Check("bank_ledger", "error", f"bank ledger {bank_ledger!r} isn't in the ledger list"))
    seen: dict[tuple, int] = {}
    years: set[str] = set()
    for ln in lines:
        n = ln.line_no
        if ln.source == "pending":
            out.append(Check("pending", "error", "not mapped yet", n))
        elif not ln.ledger:
            why = "the model asked for a CA decision" if ln.source == "model" else "no ledger yet"
            out.append(Check("unmapped", "error", f"no ledger: {why}", n))
        elif ln.ledger in pending:
            out.append(Check("new_ledger_pending", "error",
                             f"new ledger {ln.ledger!r} is waiting for the CA's approval", n))
        elif ln.ledger not in by_name:
            out.append(Check("unknown_ledger", "error", f"ledger {ln.ledger!r} isn't in the ledger list", n))
        elif ln.ledger == bank_ledger:
            out.append(Check("same_as_bank", "error", "a line can't be booked to its own bank account", n))
        else:
            voucher = voucher_for_line(ln.to_statement_line(), ln.ledger, bank_ledger, by_name[ln.ledger].is_cash_or_bank)
            if not voucher.is_balanced() or voucher.total != ln.amount:
                out.append(Check("voucher", "error", "the voucher doesn't match the statement amount", n))
        if ln.needs_review and not ln.reviewed_by:
            out.append(Check("not_reviewed", "review", "a CA hasn't reviewed the model's choice yet", n))
        key = (ln.date, ln.amount, ln.drcr, ln.narration.upper())
        if key in seen:
            out.append(Check("duplicate", "warning", f"same date, amount and narration as line {seen[key]}", n))
        else:
            seen[key] = n
        if educational_mode and ln.date.day not in (1, 2, 31):
            out.append(Check("educational_date", "warning", "TallyPrime educational mode only accepts the 1st, 2nd "
                             "and 31st of a month, so Tally will reject this voucher", n))
        years.add(financial_year(ln.date))
    if len(years) > 1:
        out.append(Check("financial_years", "warning", f"the batch spans financial years {', '.join(sorted(years))}"))
    return out
