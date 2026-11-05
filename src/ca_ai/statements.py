"""Bank statement import: a CSV or Excel export → clean lines, checked against the running balance.

PDF statements are the next step of Phase 1 (pdfplumber / Docling); for now, export to Excel or CSV.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal

from .money import format_inr, to_money
from .tables import TableError, read_table

ZERO = Decimal("0.00")

# Header names seen in Indian bank exports, normalised (lower case, punctuation → spaces).
# Order matters: a field listed earlier claims its column first.
_FIELDS: dict[str, list[str]] = {
    "date": ["txn date", "transaction date", "tran date", "date", "posting date", "value date", "value dt", "txn dt"],
    "narration": ["narration", "description", "particulars", "transaction remarks", "remarks",
                  "transaction details", "transaction description", "details"],
    "drcr": ["dr cr", "cr dr", "debit credit", "txn type", "type"],
    "debit": ["withdrawal amt", "withdrawal amount", "withdrawals", "withdrawal", "debit amount", "debit amt",
              "debit", "dr amount", "dr"],
    "credit": ["deposit amt", "deposit amount", "deposits", "deposit", "credit amount", "credit amt",
               "credit", "cr amount", "cr"],
    "amount": ["amount", "txn amount", "transaction amount", "amount inr"],
    "balance": ["closing balance", "balance amt", "balance amount", "running balance", "balance"],
    "reference": ["chq ref no", "chq no", "cheque no", "cheque number", "ref no", "reference no", "utr no",
                  "utr", "reference"],
    "expected": ["correct ledger", "expected ledger", "ledger"],  # golden-set files only
}
_DEBIT_WORDS = {"dr", "d", "debit", "withdrawal", "w"}
_CREDIT_WORDS = {"cr", "c", "credit", "deposit"}
_BALANCE_ROWS = ("opening balance", "closing balance", "balance b f", "balance brought forward",
                 "brought forward", "carried forward", "b f", "c f")
_DATE_FORMATS = ("%d/%m/%Y", "%d-%m-%Y", "%d.%m.%Y", "%d/%m/%y", "%d-%m-%y", "%d.%m.%y",
                 "%d-%b-%Y", "%d %b %Y", "%d/%b/%Y", "%d-%b-%y", "%d %b %y", "%d/%b/%y",
                 "%d-%B-%Y", "%d %B %Y", "%Y-%m-%d", "%Y/%m/%d")


@dataclass
class StatementLine:
    line_no: int
    date: date
    narration: str
    debit: Decimal = ZERO   # money paid out of the bank account
    credit: Decimal = ZERO  # money received into it
    balance: Decimal | None = None
    reference: str = ""
    expected_ledger: str | None = None  # only in golden-set files (column "correct_ledger")
    source_row: int | None = None

    @property
    def drcr(self) -> str:
        return "Dr" if self.debit > 0 else "Cr"

    @property
    def amount(self) -> Decimal:
        return self.debit if self.debit > 0 else self.credit


@dataclass
class ImportResult:
    lines: list[StatementLine]
    problems: list[str] = field(default_factory=list)
    columns: dict[str, int] = field(default_factory=dict)
    newest_first: bool = False  # True if the file listed the newest line first (lines are re-sorted)


class StatementError(ValueError):
    """The file can't be read as a bank statement."""


def read_statement(data: bytes, filename: str) -> ImportResult:
    try:
        rows = read_table(data, filename)
    except TableError as e:
        raise StatementError(str(e)) from None
    return parse_rows(rows)


def parse_date(value: object) -> date | None:
    """Day-first dates, as Indian banks print them."""
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    text = " ".join(str(value if value is not None else "").split())
    if not text:
        return None
    candidates = [text]
    if " " in text:
        candidates.append(text.split(" ")[0])  # "03/10/2026 10:15:00"
    if "T" in text:
        candidates.append(text.split("T")[0])
    for candidate in candidates:
        for fmt in _DATE_FORMATS:
            try:
                return datetime.strptime(candidate, fmt).date()
            except ValueError:
                continue
    return None


def _norm(cell: object) -> str:
    return " ".join(re.sub(r"[^a-z0-9]+", " ", str(cell).lower()).split())


def _find_columns(header: list[object]) -> dict[str, int]:
    names = [_norm(c) for c in header]
    cols: dict[str, int] = {}
    used: set[int] = set()
    for field_name, synonyms in _FIELDS.items():
        for exact in (True, False):
            hit = next((i for syn in synonyms for i, h in enumerate(names)
                        if i not in used and h and (h == syn if exact else f" {syn} " in f" {h} ")), None)
            if hit is not None:
                cols[field_name] = hit
                used.add(hit)
                break
    return cols


def _find_header(rows: list[list[object]]) -> tuple[int, dict[str, int]]:
    for i, row in enumerate(rows[:40]):
        cols = _find_columns(row)
        if {"date", "narration"} <= cols.keys() and cols.keys() & {"debit", "credit", "amount"}:
            return i, cols
    raise StatementError("couldn't find the header row: looked for Date, Narration and Debit/Credit "
                         "or Amount columns in the first 40 rows")


def _cell(row: list[object], cols: dict[str, int], key: str) -> object:
    i = cols.get(key)
    if i is None or i >= len(row) or row[i] is None:
        return ""
    return row[i]


def _filled(value: object) -> bool:
    return str(value).strip() not in ("", "-", "--")


def _money(value: object) -> Decimal | None:
    if not _filled(value):
        return ZERO
    try:
        return to_money(value)
    except ValueError:
        return None


def _split_drcr_suffix(value: object) -> tuple[object, str | None]:
    if isinstance(value, (int, float, Decimal)):
        return value, None
    text = str(value).strip()
    m = re.search(r"(?i)\s*(dr|cr)\.?$", text)
    if m:
        return text[: m.start()], m.group(1).lower()
    return text, None


def _amounts(row: list[object], cols: dict[str, int]) -> tuple[Decimal | None, Decimal]:
    if "debit" in cols or "credit" in cols:
        debit, credit = _money(_cell(row, cols, "debit")), _money(_cell(row, cols, "credit"))
        if debit is None or credit is None:
            return None, ZERO
        return abs(debit), abs(credit)
    raw, kind = _split_drcr_suffix(_cell(row, cols, "amount"))
    amount = _money(raw)
    if amount is None:
        return None, ZERO
    if kind is None:
        word = _norm(_cell(row, cols, "drcr"))
        kind = "dr" if word in _DEBIT_WORDS else "cr" if word in _CREDIT_WORDS else None
    if kind is None:  # signed amounts: negative = money out
        kind = "dr" if amount < 0 else "cr"
    return (abs(amount), ZERO) if kind == "dr" else (ZERO, abs(amount))


def _balance(row: list[object], cols: dict[str, int], problems: list[str], row_no: int) -> Decimal | None:
    raw = _cell(row, cols, "balance")
    if not _filled(raw):
        return None
    value, kind = _split_drcr_suffix(raw)
    try:
        amount = to_money(value)
    except ValueError:
        problems.append(f"row {row_no}: can't read the balance {raw!r}")
        return None
    return -amount if kind == "dr" else amount  # "Dr" balance = overdrawn


def _is_balance_row(narration: str) -> bool:
    n = f" {_norm(narration)} "
    return any(f" {phrase} " in n for phrase in _BALANCE_ROWS)


def parse_rows(rows: list[list[object]]) -> ImportResult:
    header_index, cols = _find_header(rows)
    lines: list[StatementLine] = []
    problems: list[str] = []
    opening: Decimal | None = None
    current: StatementLine | None = None
    for row_no, row in enumerate(rows[header_index + 1:], start=header_index + 2):
        raw_date = _cell(row, cols, "date")
        narration = " ".join(str(_cell(row, cols, "narration")).split())
        when = parse_date(raw_date)
        has_amount = any(_filled(_cell(row, cols, k)) for k in ("debit", "credit", "amount"))
        if not has_amount and _is_balance_row(narration):
            if opening is None and not lines:
                opening = _balance(row, cols, problems, row_no)
            continue
        if when is None:
            if current is not None and narration and not has_amount and not _filled(raw_date):
                current.narration = f"{current.narration} {narration}"  # narration wrapped onto the next row
            continue  # page headers, totals, blank rows
        debit, credit = _amounts(row, cols)
        if debit is None:
            problems.append(f"row {row_no}: can't read the amount ({narration[:40]})")
            continue
        if debit == 0 and credit == 0:
            problems.append(f"row {row_no}: no debit or credit amount ({narration[:40]})")
            continue
        if debit > 0 and credit > 0:
            problems.append(f"row {row_no}: both debit and credit are filled in ({narration[:40]})")
            continue
        current = StatementLine(
            line_no=0, date=when, narration=narration or "(no narration)", debit=debit, credit=credit,
            balance=_balance(row, cols, problems, row_no),
            reference=str(_cell(row, cols, "reference")).strip(),
            expected_ledger=str(_cell(row, cols, "expected")).strip() or None,
            source_row=row_no,
        )
        lines.append(current)
    newest_first = _fix_order(lines, problems, opening)
    for i, line in enumerate(lines, 1):
        line.line_no = i
    return ImportResult(lines, problems, cols, newest_first)


def _mismatches(lines: list[StatementLine], opening: Decimal | None) -> list[tuple[StatementLine, Decimal]]:
    bad = []
    previous = opening
    for line in lines:
        if line.balance is None:
            previous = None
            continue
        if previous is not None:
            expected = previous - line.debit + line.credit
            if expected != line.balance:
                bad.append((line, expected))
        previous = line.balance
    return bad


def _fix_order(lines: list[StatementLine], problems: list[str], opening: Decimal | None) -> bool:
    """Put lines in date order and check every running balance. Returns True if the file was newest-first."""
    newest_first = False
    bad = _mismatches(lines, opening)
    if len(lines) > 1:
        if bad:
            backward = _mismatches(list(reversed(lines)), None)
            if len(backward) < len(bad):
                lines.reverse()
                bad, newest_first = backward, True
        elif all(line.balance is None for line in lines) and lines[0].date > lines[-1].date:
            lines.reverse()
            newest_first = True
    for line, expected in bad:
        problems.append(f"row {line.source_row}: the balance doesn't follow from the line before "
                        f"(expected {format_inr(expected)}, the statement shows {format_inr(line.balance)}); "
                        "a line may be missing or misread")
    return newest_first
