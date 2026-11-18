"""Vouchers built in code from mapped statement lines (the model never writes vouchers itself)."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from decimal import Decimal

from .statements import StatementLine


@dataclass(frozen=True)
class Entry:
    ledger: str
    amount: Decimal  # positive = debit, negative = credit


@dataclass
class Voucher:
    vtype: str  # Payment | Receipt | Contra
    date: date
    narration: str
    entries: list[Entry]
    line_no: int | None = None
    reference: str = ""
    number: str = ""  # the voucher number; empty lets Tally number it (automatic numbering)

    def is_balanced(self) -> bool:
        return sum((e.amount for e in self.entries), Decimal("0")) == 0

    @property
    def total(self) -> Decimal:
        return sum((e.amount for e in self.entries if e.amount > 0), Decimal("0.00"))


def voucher_for_line(line: StatementLine, counter_ledger: str, bank_ledger: str,
                     counter_is_cash_or_bank: bool) -> Voucher:
    """Money out of the bank → Payment (Dr the ledger, Cr the bank); money in → Receipt (Dr the bank,
    Cr the ledger); to or from cash or another bank account → Contra."""
    amount = line.amount
    if line.debit > 0:
        entries = [Entry(counter_ledger, amount), Entry(bank_ledger, -amount)]
        vtype = "Contra" if counter_is_cash_or_bank else "Payment"
    else:
        entries = [Entry(bank_ledger, amount), Entry(counter_ledger, -amount)]
        vtype = "Contra" if counter_is_cash_or_bank else "Receipt"
    narration = f"{line.narration} (ref {line.reference})" if line.reference else line.narration
    return Voucher(vtype, line.date, narration, entries, line.line_no, line.reference)
