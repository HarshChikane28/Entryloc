"""The client's ledger list (chart of accounts), as in Tally: each ledger has a name and a group."""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Iterable

from .tables import read_table

# Tally's reserved groups for cash and bank ledgers; a transfer between two of them is a Contra voucher.
CASH_BANK_GROUPS = {"cash-in-hand", "bank accounts", "bank od a/c", "bank occ a/c"}


class LedgerFileError(ValueError):
    """The uploaded file isn't a ledger list."""


@dataclass(frozen=True)
class Ledger:
    name: str
    group: str = ""

    @property
    def is_cash_or_bank(self) -> bool:
        group = self.group.strip().lower()
        if group:
            return group in CASH_BANK_GROUPS
        return self.name.strip().lower() in {"cash", "petty cash"}


def _norm(text: object) -> str:
    return " ".join(re.sub(r"[^a-z0-9]+", " ", str(text).lower()).split())


def clean_ledgers(ledgers: Iterable[Ledger]) -> list[Ledger]:
    """Trim spaces and drop empty or duplicate names (Tally ledger names are unique, ignoring case)."""
    seen: set[str] = set()
    out: list[Ledger] = []
    for led in ledgers:
        name = " ".join(str(led.name).split())
        if not name or name.lower() in seen:
            continue
        seen.add(name.lower())
        out.append(Ledger(name, " ".join(str(led.group or "").split())))
    return out


NOT_A_LEDGER_LIST = ("This looks like a bank statement, not a ledger list. Upload a file with a ledger name "
                     "column and a group column (CSV or Excel).")
_DATE_LIKE = re.compile(r"^\d{1,4}[-/. ]\d{1,2}[-/. ]\d{1,4}$|^\d{1,2}[-/. ][a-z]{3,9}[-/. ]\d{2,4}$")
_NUMBER_LIKE = re.compile(r"^[\d,.\s]+(dr|cr)?$")
_STATEMENT_WORDS = ("statement of account", "account no", "narration", "withdrawal", "deposit amt", "closing balance",
                    "opening balance", "chq", "value date", "transaction date", "synthetic")


def _looks_junk(name: str) -> bool:
    text = " ".join(str(name).lower().split())
    return bool(_DATE_LIKE.match(text) or _NUMBER_LIKE.match(text) or text.startswith(_STATEMENT_WORDS))


def read_ledgers(data: bytes, filename: str) -> list[Ledger]:
    """CSV/Excel with 'ledger' (or 'name') and 'group' (or 'parent' / 'under') columns,
    or just one ledger name per row. Anything else (a bank statement, say) is refused with LedgerFileError."""
    rows = [r for r in read_table(data, filename) if any(str(c).strip() for c in r)]
    if not rows:
        return []
    header = [_norm(c) for c in rows[0]]
    name_col = next((i for i, h in enumerate(header) if h in ("ledger", "ledger name", "name", "ledgers")), None)
    group_col = next((i for i, h in enumerate(header) if h in ("group", "group name", "parent", "under")), None)

    def cell(row: list[object], col: int | None) -> str:
        return str(row[col]) if col is not None and col < len(row) and row[col] is not None else ""

    if name_col is None:
        # No header: only a plain list is fine, one ledger name per row (extra columns mean a table of something else).
        if sum(1 for r in rows if sum(1 for c in r if str(c).strip()) > 1) > len(rows) // 4:
            raise LedgerFileError(NOT_A_LEDGER_LIST)
        found = clean_ledgers(Ledger(str(r[0])) for r in rows)
        body = rows
    else:
        found = clean_ledgers(Ledger(cell(r, name_col), cell(r, group_col)) for r in rows[1:])
        body = rows[1:]
        if group_col is not None and found and sum(1 for led in found if led.group) * 2 < len(found):
            raise LedgerFileError(NOT_A_LEDGER_LIST)
    names = [cell(r, name_col) if name_col is not None else str(r[0]) for r in body]
    names = [n for n in names if n.strip()]
    if names and sum(1 for n in names if _looks_junk(n)) * 4 >= len(names):
        raise LedgerFileError(NOT_A_LEDGER_LIST)
    return found
