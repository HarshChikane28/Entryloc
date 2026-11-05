"""The client's ledger list (chart of accounts), as in Tally: each ledger has a name and a group."""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Iterable

from .tables import read_table

# Tally's reserved groups for cash and bank ledgers; a transfer between two of them is a Contra voucher.
CASH_BANK_GROUPS = {"cash-in-hand", "bank accounts", "bank od a/c", "bank occ a/c"}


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


def read_ledgers(data: bytes, filename: str) -> list[Ledger]:
    """CSV/Excel with 'ledger' (or 'name') and 'group' (or 'parent' / 'under') columns,
    or just one ledger name per row."""
    rows = [r for r in read_table(data, filename) if any(str(c).strip() for c in r)]
    if not rows:
        return []
    header = [_norm(c) for c in rows[0]]
    name_col = next((i for i, h in enumerate(header) if h in ("ledger", "ledger name", "name", "ledgers")), None)
    group_col = next((i for i, h in enumerate(header) if h in ("group", "group name", "parent", "under")), None)
    if name_col is None:
        return clean_ledgers(Ledger(str(r[0])) for r in rows)

    def cell(row: list[object], col: int | None) -> str:
        return str(row[col]) if col is not None and col < len(row) and row[col] is not None else ""

    return clean_ledgers(Ledger(cell(r, name_col), cell(r, group_col)) for r in rows[1:])
