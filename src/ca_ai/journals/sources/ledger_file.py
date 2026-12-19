"""Read an uploaded general-ledger file (CSV or Excel) and, optionally, the client's trial balance.

Which column is which is worked out from the header row (AICPA audit-data-standard names are understood), and the
user can correct the mapping. Nothing is guessed silently: ambiguous dates, rounded amounts, journals on two dates
and rows that can't be read are all reported, and unreadable rows make the completeness check fail.
"""
from __future__ import annotations

import re
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal
from zoneinfo import ZoneInfo

from ...money import parse_amount_checked
from ...tables import TableError, TableTooLarge, read_table_rows
from ..model import (ACCOUNT_CLASSES, MAX_FILE_BYTES, MAX_FILE_ROWS, MAX_LISTED_REJECTED, ZERO, Account, Dataset,
                     Journal, JournalFileError, Line, TBRow, presence_capability, sort_journals)

# ---- column roles ---------------------------------------------------------------------------------------------
GL_ROLES: dict[str, list[str]] = {
    "journal_id": ["journal id", "je number", "je_number", "entry number", "journal number", "voucher number", "vch no",
                   "transaction id", "txn id", "document number", "reference number", "entry no", "je id", "journal no",
                   "voucher no", "trans #", "trans no", "trans num", "num", "doc no", "document no", "entry", "voucher",
                   "ref no", "txn no", "transaction no"],
    "line_no": ["line", "line no", "je_line_number", "line number"],
    "posting_date": ["posting date", "effective date", "effective_date", "gl date", "voucher date", "date",
                     "transaction date"],
    "entry_date": ["entry date", "entry_date", "date entered", "created date", "created on", "input date", "create date"],
    "document_date": ["document date", "invoice date", "doc date"],
    "journal_type": ["journal type", "voucher type", "transaction type", "je type", "type"],
    "source": ["source", "source code", "journal source", "origin", "manual"],
    "document_ref": ["document ref", "document reference", "reference", "invoice number", "supplier invoice no", "ref"],
    "account_code": ["account code", "account number", "gl account number", "gl_account_number", "nominal code",
                     "ledger code", "account no"],
    "account_class": ["account class", "account type", "class", "category"],
    "account_name": ["account name", "account", "ledger", "ledger name", "nominal", "gl account name"],
    "debit": ["debit", "dr", "debit amount"],
    "credit": ["credit", "cr", "credit amount"],
    "indicator": ["amount_credit_debit_indicator", "amount credit debit indicator", "debit credit indicator",
                  "d/c", "dr/cr", "debit/credit"],
    "amount": ["amount", "net amount"],
    "journal_description": ["je_header_description", "journal description", "header description"],
    "description": ["description", "narration", "memo", "line description", "je_line_description", "details",
                    "particulars"],
    "entered_by": ["entered by", "entered_by", "created by", "user", "user id", "posted by", "prepared by"],
    "modified_by": ["last modified by", "last_modified_by", "modified by"],
    "modified_at": ["last modified date", "last_modified_date", "modified date", "modified at"],
}
TB_ROLES: dict[str, list[str]] = {
    "account_code": ["account code", "account number", "gl account number", "nominal code", "ledger code", "code",
                     "account no"],
    "account_class": ["account class", "account type", "class", "category", "type"],
    "account_name": ["account name", "account", "ledger", "ledger name", "nominal", "name", "description"],
    "opening_debit": ["opening debit", "opening dr"],
    "opening_credit": ["opening credit", "opening cr"],
    "closing_debit": ["closing debit", "closing dr", "debit"],
    "closing_credit": ["closing credit", "closing cr", "credit"],
    "opening": ["opening balance", "opening", "ob", "balance b/f", "balance b f", "brought forward"],
    "closing": ["closing balance", "closing", "balance", "cb", "balance c/f", "balance c f", "carried forward"],
}
ROLE_LABELS = {
    "journal_id": "journal id", "posting_date": "posting date", "account_code": "account code",
    "account_name": "account name", "debit": "debit", "credit": "credit", "amount": "amount",
}
_STATEMENT_WORDS = ("narration", "withdrawal", "deposit amt", "closing balance", "chq", "value date",
                    "statement of account")

CLASS_WORDS: list[tuple[str, tuple[str, ...]]] = [
    ("suspense", ("suspense", "clearing")),
    ("cash", ("bank", "cash", "petty cash")),
    ("receivable", ("debtor", "receivable", "accounts receivable", "ar")),
    ("payable", ("creditor", "payable", "accounts payable", "ap")),
    ("tax", ("vat", "gst", "tax", "duties", "paye")),
    ("revenue", ("income", "revenue", "sales", "turnover")),
    ("expense", ("expense", "cost", "overhead", "cogs", "purchases", "wages", "salaries", "rent")),
    ("equity", ("equity", "capital", "reserves", "retained")),
    ("liability", ("liability", "liabilities", "loan", "accrual", "provision")),
    ("asset", ("asset", "stock", "inventory", "prepayment", "deposit")),
]
MANUAL_VALUES = {"adjusting journal", "manual journal entry", "reversing journal", "journal entry", "manual", "mj", "gj", "general journal", "journal", "jnl", "jv", "yes", "y", "true"}
_CTRL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_EXCEL_SERIAL = re.compile(r"^\d{5}(\.\d+)?$")
_ISO = re.compile(r"^\d{4}-\d{2}-\d{2}(?:[T ]\d{1,2}:\d{2}(?::\d{2}(?:\.\d+)?)?\s*(?:Z|[+-]\d{2}:?\d{2})?)?$")
_NUMERIC_DATE = re.compile(r"^(\d{1,4})[/.\- ](\d{1,2})[/.\- ](\d{2,4})(?:[ T]\d{1,2}:\d{2}.*)?$")
_NAMED_DATE = re.compile(r"^(\d{1,2})[-/ .]([A-Za-z]{3,9})[-/ .,]+(\d{2,4})(?:[ T]\d{1,2}:\d{2}.*)?$")
_MONTHS = {m: i for i, names in enumerate(
    [("jan", "january"), ("feb", "february"), ("mar", "march"), ("apr", "april"), ("may",), ("jun", "june"),
     ("jul", "july"), ("aug", "august"), ("sep", "sept", "september"), ("oct", "october"), ("nov", "november"),
     ("dec", "december")], 1) for m in names}


def norm_header(text: object) -> str:
    return " ".join(re.sub(r"[^0-9a-z]+", " ", str(text if text is not None else "").casefold()).split())


def norm_name(text: object) -> str:
    return " ".join(str(text if text is not None else "").casefold().split())


def cell_text(cell: object) -> str:
    if cell is None:
        return ""
    if isinstance(cell, bool):
        return "yes" if cell else "no"
    if isinstance(cell, float) and cell == int(cell) and abs(cell) < 1e15:
        return str(int(cell))
    if isinstance(cell, datetime):
        return cell.isoformat(sep=" ")
    if isinstance(cell, date):
        return cell.isoformat()
    return _CTRL.sub("", str(cell)).strip()


def match_roles(header: list[object], roles: dict[str, list[str]]) -> dict[str, int]:
    """Map roles to column numbers: exact matches first, then a synonym (5+ characters) inside a header."""
    names = [norm_header(h) for h in header]
    found: dict[str, int] = {}
    used: set[int] = set()
    for exact in (True, False):
        for role, synonyms in roles.items():
            if role in found:
                continue
            for syn in (norm_header(s) for s in synonyms):
                if not exact and len(syn) < 5:
                    continue
                hit = next((i for i, h in enumerate(names) if i not in used and h
                            and (h == syn if exact else re.search(rf"(^|\W){re.escape(syn)}($|\W)", h))), None)
                if hit is not None:
                    found[role] = hit
                    used.add(hit)
                    break
    return found


def find_header(rows: list[list[object]], roles: dict[str, list[str]], minimum: int, scan: int = 30
                ) -> tuple[int, dict[str, int]]:
    best: tuple[int, dict[str, int]] | None = None
    for i, row in enumerate(rows[:scan]):
        found = match_roles(row, roles)
        if len(found) >= minimum and (best is None or len(found) > len(best[1])):
            best = (i, found)
            if len(found) >= minimum + 3:
                break
    if best is None:
        raise JournalFileError("can't find a header row with recognisable column names (journal id, posting date, "
                               "account, debit, credit...)")
    return best


def apply_column_map(header: list[object], found: dict[str, int], column_map: dict[str, str] | None,
                     roles: dict[str, list[str]]) -> dict[str, int]:
    """The user's own role → header choices win over the automatic ones."""
    if not column_map:
        return found
    out = dict(found)
    names = [norm_header(h) for h in header]
    for role, wanted in column_map.items():
        if role not in roles:
            raise JournalFileError(f"unknown column role {role!r}")
        if wanted in (None, ""):
            out.pop(role, None)
            continue
        idx = next((i for i, n in enumerate(names) if n == norm_header(wanted)), None)
        if idx is None:
            raise JournalFileError(f"there is no column headed {wanted!r} (for {role})")
        for r, i in list(out.items()):
            if i == idx and r != role:
                del out[r]
        out[role] = idx
    return out


# ---- classes ----------------------------------------------------------------------------------------------------
CLASS_SYNONYMS = {
    "cash": "cash", "bank": "cash", "cash and bank": "cash", "cash at bank": "cash",
    "receivable": "receivable", "receivables": "receivable", "debtors": "receivable", "debtor": "receivable",
    "ar": "receivable", "accounts receivable": "receivable", "trade debtors": "receivable",
    "payable": "payable", "payables": "payable", "creditors": "payable", "creditor": "payable", "ap": "payable",
    "accounts payable": "payable", "trade creditors": "payable",
    "revenue": "revenue", "income": "revenue", "sales": "revenue", "turnover": "revenue",
    "expense": "expense", "expenses": "expense", "cost": "expense", "overhead": "expense", "overheads": "expense",
    "cogs": "expense", "cost of sales": "expense",
    "asset": "asset", "assets": "asset", "fixed asset": "asset", "current asset": "asset",
    "liability": "liability", "liabilities": "liability",
    "equity": "equity", "capital": "equity", "reserves": "equity",
    "tax": "tax", "vat": "tax", "gst": "tax", "duties": "tax", "duties and taxes": "tax",
    "suspense": "suspense", "clearing": "suspense", "other": "other",
}


def class_from_text(text: str) -> str | None:
    t = norm_header(text)
    if not t:
        return None
    if t in CLASS_SYNONYMS:
        return CLASS_SYNONYMS[t]
    for cls in ACCOUNT_CLASSES:
        if t == cls:
            return cls
    return None


def guess_class(name: str) -> str:
    words = set(norm_header(name).split())
    text = " " + norm_header(name) + " "
    for cls, keys in CLASS_WORDS:
        for k in keys:
            if (" " in k and f" {k} " in text) or k in words or (len(k) > 4 and k in text):
                return cls
    return "other"


_TYPE_KEYWORDS = [
    ("credit_note", ("credit note", "credit memo", "cn", "crn")),
    ("debit_note", ("debit note", "debit memo", "dn", "dbn")),
    ("journal", ("journal", "jnl", "jv", "mj", "gj", "general journal")),
    ("sales", ("sales", "sale", "invoice", "si", "inv")),
    ("purchase", ("purchase", "purchases", "bill", "pi", "pinv")),
    ("receipt", ("receipt", "receipts", "rc", "rcpt")),
    ("payment", ("payment", "payments", "py", "pmt")),
    ("contra", ("contra", "transfer")),
]


def guess_base_type(type_text: str) -> str:
    t = norm_header(type_text)
    if not t:
        return "other"
    tokens = set(t.split())
    for base, keys in _TYPE_KEYWORDS:
        for k in keys:
            if (" " in k and k in t) or k in tokens:
                return base
    return "other"


# ---- problems, with a cap per kind ------------------------------------------------------------------------------
class _Problems:
    def __init__(self, per_kind: int = 20):
        self.per_kind, self.items, self.counts = per_kind, [], Counter()

    def add(self, kind: str, message: str) -> None:
        self.counts[kind] += 1
        if self.counts[kind] <= self.per_kind:
            self.items.append((kind, message))

    def render(self) -> list[str]:
        out = [m for _, m in self.items]
        for kind, n in self.counts.items():
            if n > self.per_kind:
                out.append(f"{kind}: {n - self.per_kind} more like these (not listed)")
        return out


# ---- dates ------------------------------------------------------------------------------------------------------
def _to_zone(dt: datetime, tz: ZoneInfo) -> date:
    return (dt.astimezone(tz) if dt.tzinfo is not None else dt).date()


def _year(y: str) -> int:
    """A 4-digit year as is; 1 or 2 digits as 20xx / 19xx; anything else (3 digits, 5+) is no year (-1, never a date)."""
    n = int(y)
    if len(y) == 4:
        return n
    return (2000 + n if n < 70 else 1900 + n) if len(y) <= 2 else -1


def _make_date(y: int, m: int, d: int) -> date | str:
    try:
        return date(y, m, d)
    except ValueError:
        return f"{d:02d}/{m:02d}/{y} isn't a real date"


def parse_date_column(values: list[object], column: str, tz: ZoneInfo, forced: str | None,
                      default: str) -> tuple[list[date | str | None], str, bool]:
    """Dates in one column → (date, an error text, or None for a blank cell per value), the order used, and whether the
    order was only assumed because no date in the column could tell dmy from mdy."""
    parsed: list[object] = []
    firsts_over, seconds_over, ambiguous = False, False, 0
    for v in values:
        if v is None or (isinstance(v, str) and not v.strip()):
            parsed.append(None)
            continue
        if isinstance(v, datetime):
            parsed.append(_to_zone(v, tz))
            continue
        if isinstance(v, date):
            parsed.append(v)
            continue
        if isinstance(v, (int, float, Decimal)) and not isinstance(v, bool):
            parsed.append("looks like an Excel date serial number; format the column as a date")
            continue
        text = " ".join(str(v).split())
        if _EXCEL_SERIAL.match(text):
            parsed.append(f"'{text}' looks like an Excel date serial number typed as text; format the column as a date")
            continue
        if _ISO.match(text):
            try:
                dt = datetime.fromisoformat(text.replace("Z", "+00:00") if text.endswith("Z") else text)
                parsed.append(_to_zone(dt, tz))
            except ValueError:
                parsed.append(f"'{text}' isn't a real date")
            continue
        named = _NAMED_DATE.match(text)
        if named:
            month = _MONTHS.get(named.group(2).lower())
            if month is None:
                parsed.append(f"'{text}' has an unknown month name")
            else:
                got = _make_date(_year(named.group(3)), month, int(named.group(1)))
                parsed.append(got if isinstance(got, date) else f"'{text}' isn't a real date")
            continue
        m = _NUMERIC_DATE.match(text)
        if m:
            a, b, c = m.group(1), m.group(2), m.group(3)
            if len(a) == 4:  # 2026/03/31
                got = _make_date(int(a), int(b), int(c) if len(c) <= 2 else int(c[:2]))
                parsed.append(got if isinstance(got, date) else f"'{text}' isn't a real date")
                continue
            ia, ib = int(a), int(b)
            if ia > 12:
                firsts_over = True
            if ib > 12:
                seconds_over = True
            if ia <= 12 and ib <= 12 and ia != ib:
                ambiguous += 1
            parsed.append(("num", ia, ib, c, text))
            continue
        parsed.append(f"'{text}' isn't a date format Entryloc reads (use 2026-03-31, 31/03/2026 or 31-Mar-2026)")
    if forced and forced not in ("dmy", "mdy", "ymd"):
        raise JournalFileError("date order must be dmy, mdy or ymd")
    assumed = False
    order = forced
    if order is None:
        if firsts_over and seconds_over:
            raise JournalFileError(f"mixed date orders in {column}: some dates are day-first and some month-first; "
                                   "fix the file or choose the date order")
        if firsts_over:
            order = "dmy"
        elif seconds_over:
            order = "mdy"
        else:
            order = default
            assumed = ambiguous > 0
    out: list[date | str | None] = []
    for p in parsed:
        if isinstance(p, tuple):
            _, ia, ib, c, text = p
            y = _year(c)
            if order == "ymd":  # yy/mm/dd
                got = _make_date(_year(str(ia)) if ia > 31 else ia + 2000, ib, int(c[:2]))
            elif order == "mdy":
                got = _make_date(y, ia, ib)
            else:
                got = _make_date(y, ib, ia)
            out.append(got if isinstance(got, date) else f"'{text}' isn't a real date")
        else:
            out.append(p)  # type: ignore[arg-type]
    shown = order if (ambiguous or firsts_over or seconds_over or forced) else "iso"
    return out, shown, assumed


# ---- the GL -----------------------------------------------------------------------------------------------------
@dataclass
class GLRead:
    journals: list[Journal]
    account_names: dict[str, str]       # key → name
    account_codes: dict[str, str]       # key → code
    account_classes: dict[str, str]     # key → class text from the file (may be missing)
    has_codes: bool
    problems: list[str]
    rejected: list[str]
    rejected_total: int
    outside_period: int
    roles: dict[str, str]               # role → header text
    date_order: str
    date_order_assumed: bool
    notes: list[str] = field(default_factory=list)
    entry_col: bool = False
    users_col: bool = False
    doc_date_col: bool = False
    manual_col: bool = False


def _check_size(data: bytes, name: str) -> None:
    if len(data) > MAX_FILE_BYTES:
        raise JournalFileError(f"{name} is larger than 100 MB; split it by period", 413)
    if not data.strip():
        raise JournalFileError(f"{name} is empty")


def _rows(data: bytes, name: str, info: dict) -> list[list[object]]:
    _check_size(data, name)
    try:
        return read_table_rows(data, name, MAX_FILE_ROWS, info)
    except TableTooLarge as e:
        raise JournalFileError(f"{name}: {e}", 413) from None
    except TableError as e:
        raise JournalFileError(str(e)) from None


def _looks_like_statement(header: list[object]) -> bool:
    text = " ".join(norm_header(h) for h in header)
    if sum(1 for w in _STATEMENT_WORDS if w in text) >= 2:
        return True
    names = [norm_header(h) for h in header]  # date, reference, description, debit, credit, balance: no account column
    return ("balance" in names and "debit" in names and "credit" in names and "description" in names
            and not any("account" in n or "ledger" in n or "code" in n for n in names))


def _locate_gl(rows: list[list[object]], column_map: dict[str, str] | None) -> tuple[int, dict[str, int]]:
    if not any(any(cell_text(c) for c in r) for r in rows):
        raise JournalFileError("the file is empty")
    try:
        hdr_i, found = find_header(rows, GL_ROLES, 3)
    except JournalFileError:
        if column_map:  # the user is naming the columns themselves: the header is the first filled row
            hdr_i, found = next(i for i, r in enumerate(rows) if any(cell_text(c) for c in r)), {}
            return _finish_locate(rows, hdr_i, found, column_map)
        for r in rows[:30]:
            if _looks_like_statement(r):
                raise JournalFileError("This looks like a bank statement, not a general-ledger export. Audit mode needs "
                                       "the books' journals: one row per journal line with a journal id, posting date, "
                                       "account and debit/credit.") from None
        raise
    return _finish_locate(rows, hdr_i, found, column_map)


def _finish_locate(rows: list[list[object]], hdr_i: int, found: dict[str, int],
                   column_map: dict[str, str] | None) -> tuple[int, dict[str, int]]:
    header = rows[hdr_i]
    found = apply_column_map(header, found, column_map, GL_ROLES)
    no_account = "account_code" not in found and "account_name" not in found
    if (no_account or "journal_id" not in found) and _looks_like_statement(header):
        raise JournalFileError("This looks like a bank statement, not a general-ledger export. Audit mode needs the "
                               "books' journals: one row per journal line with a journal id, posting date, account "
                               "and debit/credit.")
    missing = []
    if "journal_id" not in found:
        missing.append("journal id")
    if "posting_date" not in found:
        missing.append("posting date")
    if "account_code" not in found and "account_name" not in found:
        missing.append("account (code or name)")
    if not (("debit" in found and "credit" in found) or "amount" in found):
        missing.append("debit and credit (or a signed amount)")
    if missing:
        have = ", ".join(f"{r.replace('_', ' ')} = '{cell_text(header[i])}'" for r, i in found.items()) or "none"
        raise JournalFileError(f"This doesn't look like a general-ledger export: no column for {', '.join(missing)}. "
                               f"Columns recognised: {have}.")
    return hdr_i, found


def preview_gl(data: bytes, filename: str, date_order: str | None = None, jurisdiction: str = "uk",
               tz: str = "UTC", column_map: dict[str, str] | None = None) -> dict:
    """What Entryloc understood of the header, before the user uploads for real."""
    info: dict = {}
    rows = _rows(data, filename, info)
    try:
        hdr_i, found = _locate_gl(rows, column_map)
    except JournalFileError as e:
        text = str(e)
        if not (text.startswith("This doesn't look like a general-ledger") or text.startswith("can't find a header")):
            raise  # a bank statement, an empty file, or a column map that names a heading the file hasn't got
        # The columns can't all be found by name: show the file's own headings so the user can choose them (spec 1.7).
        first = next((r for r in rows[:30] if sum(1 for c in r if cell_text(c)) >= 3), None)
        if first is None or not all(cell_text(c).isprintable() and len(cell_text(c)) <= 80 for c in first):
            raise
        body = [r for r in rows[rows.index(first) + 1:rows.index(first) + 2001] if any(cell_text(c) for c in r)]
        header = [cell_text(h) for h in first]
        return {"columns": {}, "unmapped": [h for h in header if h], "sample_rows": [[cell_text(c) for c in r] for r in body[:5]],
                "header": header, "date_order": None, "date_order_assumed": False, "problems": [text],
                "roles": list(GL_ROLES), "needs_mapping": True,
                "required_roles": ["journal_id", "posting_date", "account_name", "debit", "credit"]}
    header = rows[hdr_i]
    body = [r for r in rows[hdr_i + 1:hdr_i + 2001] if any(cell_text(c) for c in r)]
    problems: list[str] = []
    order, assumed, shown = "iso", False, "iso"
    if "posting_date" in found:
        col = [r[found["posting_date"]] if found["posting_date"] < len(r) else "" for r in body]
        try:
            _, shown, assumed = parse_date_column(col, "posting date", ZoneInfo(tz), date_order, default_order(jurisdiction))
            order = shown
        except JournalFileError as e:
            problems.append(str(e))
    unmapped = [cell_text(h) for i, h in enumerate(header) if i not in found.values() and cell_text(h)]
    return {"columns": {role: cell_text(header[i]) for role, i in found.items()}, "unmapped": unmapped,
            "sample_rows": [[cell_text(c) for c in r] for r in body[:5]], "header": [cell_text(h) for h in header],
            "date_order": order, "date_order_assumed": assumed, "problems": problems,
            "roles": list(GL_ROLES), "needs_mapping": False,
            "required_roles": ["journal_id", "posting_date", "account_name", "debit", "credit"]}


def refuse_wrong_file(data: bytes, filename: str, column_map: dict[str, str] | None = None) -> None:
    """At upload: say at once, with a 400, when the file is clearly a bank statement or a trial balance rather than a
    general ledger. Anything merely unreadable is left for the load to report (the user can map the columns)."""
    rows = _rows(data, filename, {})
    try:
        _locate_gl(rows, column_map)
        return
    except JournalFileError as e:
        if "bank statement" in str(e):
            raise
    for r in rows[:30]:
        if _looks_like_statement(r):
            raise JournalFileError("This looks like a bank statement, not a general-ledger export. Audit mode needs "
                                   "the books' journals: one row per journal line with a journal id, posting date, "
                                   "account and debit/credit.")
    try:
        _, tb_found = find_header(rows, TB_ROLES, 3)
    except JournalFileError:
        return
    if ("account_code" in tb_found or "account_name" in tb_found) and (
            "closing" in tb_found or "opening" in tb_found or "opening_debit" in tb_found or "opening_credit" in tb_found):
        raise JournalFileError("This looks like a trial balance, not a general ledger: it has balances per account but no "
                               "journal ids or dates. Upload the general ledger (one row per journal line) here, and the "
                               "trial balance in its own box.")


def default_order(jurisdiction: str) -> str:
    return "dmy" if jurisdiction in ("uk", "india") else "mdy"


def _amount(cell: object) -> tuple[Decimal | None, bool]:
    if cell is None or (isinstance(cell, str) and not cell.strip()):
        return None, False
    return parse_amount_checked(cell)


def read_gl(data: bytes, filename: str, *, period_start: date, period_end: date, jurisdiction: str, tz: str,
            column_map: dict[str, str] | None = None, date_order: str | None = None) -> GLRead:
    info: dict = {}
    rows = _rows(data, filename, info)
    skipped = info.get("skipped", 0)
    hdr_i, found = _locate_gl(rows, column_map)
    header = rows[hdr_i]
    zone = ZoneInfo(tz)
    problems = _Problems()
    notes: list[str] = []
    body: list[tuple[int, list[object]]] = [(skipped + hdr_i + 2 + k, r) for k, r in enumerate(rows[hdr_i + 1:])
                                            if any(cell_text(c) != "" for c in r)]

    def col(role: str) -> list[object]:
        i = found.get(role)
        return [(r[i] if i is not None and i < len(r) else "") for _, r in body]

    dates: dict[str, list] = {}
    orders: dict[str, tuple[str, bool]] = {}
    for role in ("posting_date", "entry_date", "document_date", "modified_at"):
        if role in found:
            label = cell_text(header[found[role]]) or role
            dates[role], used, assumed = parse_date_column(col(role), label, zone, date_order, default_order(jurisdiction))
            orders[role] = (used, assumed)
    order, assumed = orders.get("posting_date", ("iso", False))
    if assumed:
        notes.append(f"date order assumed {'dd/mm/yyyy' if order == 'dmy' else 'mm/dd/yyyy'}; no date in the file "
                     "could tell")

    has_codes = "account_code" in found
    has_names = "account_name" in found
    by_norm: dict[str, str] = {}          # normalised key → account key (names compared casefolded)
    names: dict[str, str] = {}
    codes: dict[str, str] = {}
    classes: dict[str, str] = {}
    rejected: list[str] = []
    rejected_total = 0
    groups: dict[str, list[tuple[int, int, Line, dict]]] = defaultdict(list)
    use_indicator = "indicator" in found and "amount" in found
    signed_note = False

    def reject(rownum: int, why: str) -> None:
        nonlocal rejected_total
        rejected_total += 1
        if len(rejected) < MAX_LISTED_REJECTED:
            rejected.append(f"row {rownum}: {why}")

    for n, (rownum, row) in enumerate(body):
        def g(role: str) -> object:
            i = found.get(role)
            return row[i] if i is not None and i < len(row) else ""
        jid = cell_text(g("journal_id"))
        if not jid:
            reject(rownum, "no journal id")
            continue
        pd = dates["posting_date"][n]
        if pd is None:
            reject(rownum, "no posting date")
            continue
        if isinstance(pd, str):
            reject(rownum, f"posting date: {pd}")
            continue
        for role in ("entry_date", "document_date", "modified_at"):
            if role in dates and isinstance(dates[role][n], str):
                problems.add(f"{role} unreadable", f"row {rownum}: {role.replace('_', ' ')}: {dates[role][n]}")
                dates[role][n] = None
        code = cell_text(g("account_code")) if has_codes else ""
        name = cell_text(g("account_name")) if has_names else ""
        if not code and not name:
            reject(rownum, "no account")
            continue
        try:
            if "debit" in found and "credit" in found:
                d, d_round = _amount(g("debit"))
                c, c_round = _amount(g("credit"))
                if d is None and c is None:
                    reject(rownum, "no debit or credit amount")
                    continue
                d, c = d or ZERO, c or ZERO
                if d_round or c_round:
                    problems.add("amounts rounded", f"row {rownum}: an amount had more than 2 decimals and was rounded half-up")
                if d < 0:
                    c, d = c + (-d), ZERO
                    problems.add("negative debit", f"row {rownum}: a negative debit was read as a credit")
                if c < 0:
                    d, c = d + (-c), ZERO
                    problems.add("negative credit", f"row {rownum}: a negative credit was read as a debit")
                if d > 0 and c > 0:
                    problems.add("both sides", f"row {rownum}: debit and credit are both filled; the difference was used")
                    d, c = (d - c, ZERO) if d >= c else (ZERO, c - d)
            else:
                amt, rounded = _amount(g("amount"))
                if amt is None:
                    reject(rownum, "no amount")
                    continue
                if rounded:
                    problems.add("amounts rounded", f"row {rownum}: the amount had more than 2 decimals and was rounded half-up")
                if use_indicator:
                    ind = cell_text(g("indicator")).casefold().rstrip(".")
                    if ind in ("d", "dr", "debit"):
                        side = "d"
                    elif ind in ("c", "cr", "credit"):
                        side = "c"
                    else:
                        reject(rownum, f"debit/credit indicator {ind!r} isn't D or C")
                        continue
                    d, c = (abs(amt), ZERO) if side == "d" else (ZERO, abs(amt))
                    if amt < 0:
                        problems.add("negative amount", f"row {rownum}: a negative amount with a D/C indicator; its size was used")
                else:
                    signed_note = True
                    d, c = (amt, ZERO) if amt >= 0 else (ZERO, -amt)
        except ValueError as e:
            reject(rownum, str(e))
            continue
        # the account
        if has_codes and code:
            akey = code
            if akey not in names or (name and not names[akey]):
                names[akey] = name or names.get(akey, "")
            elif name and names[akey] != name and norm_name(names[akey]) != norm_name(name):
                problems.add("account name differs", f"account {code} appears as '{names[akey]}' and '{name}'; the first is used")
            codes[akey] = code
        else:
            nk = norm_name(name)
            akey = by_norm.setdefault(nk, name)
            names.setdefault(akey, name)
        cls_text = cell_text(g("account_class")) if "account_class" in found else ""
        if cls_text and akey not in classes:
            c0 = class_from_text(cls_text)
            if c0:
                classes[akey] = c0
        desc = cell_text(g("description"))
        groups[(f"{cell_text(g('journal_type'))}|{jid}" if "journal_type" in found else jid)].append(
            (n, rownum, Line(0, akey, d, c, desc),
             {"pd": pd, "jid": jid, "jtype": cell_text(g("journal_type")), "src": cell_text(g("source")),
              "ref": cell_text(g("document_ref")), "jdesc": cell_text(g("journal_description")),
              "ed": dates["entry_date"][n] if "entry_date" in dates else None,
              "dd": dates["document_date"][n] if "document_date" in dates else None,
              "by": cell_text(g("entered_by")), "mby": cell_text(g("modified_by")),
              "mat": dates["modified_at"][n] if "modified_at" in dates else None,
              "lno": cell_text(g("line_no"))}))
    if signed_note:
        notes.append("amounts are one signed column with no debit/credit indicator: positive = debit, negative = credit")

    journals: list[Journal] = []
    outside = 0
    for key, items in groups.items():
        items.sort(key=lambda t: (int(t[3]["lno"]) if t[3]["lno"].isdigit() else 0, t[0]))
        metas = [t[3] for t in items]
        first = metas[0]
        pds = sorted({m["pd"] for m in metas})
        pd = pds[0]
        if len(pds) > 1:
            problems.add("journal on several dates", f"journal {first['jid']} has lines on {len(pds)} dates; the earliest is used")
        if pd < period_start or pd > period_end:
            outside += 1
            continue
        lines = []
        for k, t in enumerate(items, 1):
            ln = t[2]
            ln.line_no = k
            lines.append(ln)

        def pick(field_name: str):
            return next((m[field_name] for m in metas if isinstance(m[field_name], date)), None)

        type_text = first["jtype"]
        src = next((m["src"] for m in metas if m["src"]), "")
        manual: bool | None = None
        if "source" in found or "journal_type" in found:
            probe = src or type_text
            if probe:
                manual = norm_header(probe) in MANUAL_VALUES
        ed, dd, mat = pick("ed"), pick("dd"), pick("mat")
        narration = first["jdesc"] or next((ln.description for ln in lines if ln.description), "")
        journals.append(Journal(
            key=key, number=first["jid"], jtype=type_text, base_type=guess_base_type(type_text or src),
            manual=manual, posting_date=pd, entry_date=ed,
            document_date=dd, document_ref=next((m["ref"] for m in metas if m["ref"]), ""),
            entered_by=(next((m["by"] for m in metas if m["by"]), "") if "entered_by" in found else None),
            modified_by=(next((m["mby"] for m in metas if m["mby"]), "") if "modified_by" in found else None),
            modified_at=(mat if isinstance(mat, datetime) else (datetime.combine(mat, datetime.min.time()) if mat else None)),
            narration=narration, flags=frozenset(), lines=lines,
            source_ref=f"rows {min(t[1] for t in items)}-{max(t[1] for t in items)}"))
    return GLRead(
        journals=sort_journals(journals), account_names=names, account_codes=codes, account_classes=classes,
        has_codes=has_codes, problems=problems.render(), rejected=rejected, rejected_total=rejected_total,
        outside_period=outside, roles={r: cell_text(header[i]) for r, i in found.items()},
        date_order=order, date_order_assumed=assumed, notes=notes, entry_col="entry_date" in found,
        users_col="entered_by" in found, doc_date_col="document_date" in found,
        manual_col="source" in found or "journal_type" in found)


# ---- the trial balance ------------------------------------------------------------------------------------------
@dataclass
class TBFileRow:
    code: str
    name: str
    cls_text: str
    opening: Decimal | None
    closing: Decimal


def read_tb_file(data: bytes, filename: str) -> tuple[list[TBFileRow], list[str], bool]:
    """The client's trial balance, debit-positive. Returns (rows, problems, has_opening_balances)."""
    info: dict = {}
    rows = _rows(data, filename, info)
    try:
        hdr_i, found = find_header(rows, TB_ROLES, 2)
    except JournalFileError:
        raise JournalFileError("This doesn't look like a trial balance: it needs an account code or name and a "
                               "closing balance (or closing debit and credit) column.") from None
    if "account_code" not in found and "account_name" not in found:
        raise JournalFileError("The trial balance needs an account code or account name column.")
    if "closing" not in found and not ("closing_debit" in found or "closing_credit" in found):
        raise JournalFileError("The trial balance needs a closing balance column (or closing debit and credit columns).")
    problems = _Problems()
    out: list[TBFileRow] = []
    seen: dict[tuple[str, str], int] = {}
    has_opening = "opening" in found or "opening_debit" in found or "opening_credit" in found
    for k, row in enumerate(rows[hdr_i + 1:]):
        if not any(cell_text(c) for c in row):
            continue
        rownum = info.get("skipped", 0) + hdr_i + 2 + k

        def g(role: str) -> object:
            i = found.get(role)
            return row[i] if i is not None and i < len(row) else ""
        code = cell_text(g("account_code"))
        name = cell_text(g("account_name"))
        if not code and not name:
            continue
        if re.match(r"(?i)^\s*(total|totals|grand total)\b", name or code):
            continue  # a totals row isn't an account
        try:
            def one(single: str, dr: str, cr: str) -> Decimal | None:
                if single in found:
                    v, r = _amount(g(single))
                    if r:
                        problems.add("tb rounded", f"trial balance row {rownum}: more than 2 decimals, rounded half-up")
                    return v
                if dr in found or cr in found:
                    a, ra = _amount(g(dr))
                    b, rb = _amount(g(cr))
                    if a is None and b is None:
                        return None
                    if ra or rb:
                        problems.add("tb rounded", f"trial balance row {rownum}: more than 2 decimals, rounded half-up")
                    return (a or ZERO) - (b or ZERO)
                return None
            opening = one("opening", "opening_debit", "opening_credit")
            closing = one("closing", "closing_debit", "closing_credit")
        except ValueError as e:
            raise JournalFileError(f"trial balance row {rownum}: {e}") from None
        if has_opening and opening is None:
            opening = ZERO
        ident = (code, norm_name(name))
        if ident in seen:
            problems.add("tb duplicate", f"trial balance row {rownum}: account {code or name} is listed twice; the figures were added")
            prev = out[seen[ident]]
            prev.closing += closing or ZERO
            if opening is not None:
                prev.opening = (prev.opening or ZERO) + opening
            continue
        seen[ident] = len(out)
        out.append(TBFileRow(code, name, cell_text(g("account_class")), opening, closing or ZERO))
    return out, problems.render(), has_opening


# ---- put it together --------------------------------------------------------------------------------------------
def build_accounts(gl: GLRead, tb: list[TBFileRow] | None) -> tuple[dict[str, Account], dict[str, str], list[str]]:
    """Accounts for the run (the GL's, plus any only the trial balance has). Returns (accounts, tb row → key, problems)."""
    problems: list[str] = []
    tb_class: dict[str, str] = {}
    tb_key: dict[int, str] = {}
    accounts_by_key: dict[str, tuple[str, str]] = {k: (gl.account_names.get(k, ""), gl.account_codes.get(k, ""))
                                                   for k in set(gl.account_names)}
    by_code = {code: k for k, (_, code) in accounts_by_key.items() if code}
    by_name = {norm_name(nm): k for k, (nm, _) in accounts_by_key.items() if nm}
    tb_has_codes = bool(tb) and any(r.code for r in tb)
    both_codes = gl.has_codes and tb_has_codes
    extra: dict[str, tuple[str, str]] = {}
    for i, row in enumerate(tb or []):
        key = None
        if both_codes and row.code:
            key = by_code.get(row.code)
        elif not both_codes and row.name:
            key = by_name.get(norm_name(row.name))
            if key is None and not row.name and row.code:
                key = by_code.get(row.code)
        if key is None:
            key = row.code or row.name
            if key in accounts_by_key or key in extra:
                key = f"tb:{key}"
            extra[key] = (row.name or row.code, row.code)
        tb_key[i] = key
        c0 = class_from_text(row.cls_text) if row.cls_text else None
        if c0:
            tb_class[key] = c0
    accounts: dict[str, Account] = {}
    for key, (name, code) in {**accounts_by_key, **extra}.items():
        shown = name or code or key
        file_cls = gl.account_classes.get(key) or tb_class.get(key)
        if file_cls:
            accounts[key] = Account(key, shown, code, "", file_cls, "source")
        else:
            accounts[key] = Account(key, shown, code, "", guess_class(shown), "guessed")
    return accounts, {str(i): k for i, k in tb_key.items()}, problems


def load_dataset_from_files(gl_data: bytes, gl_name: str, tb_data: bytes | None, tb_name: str | None, *,
                            period_start: date, period_end: date, jurisdiction: str, tz: str, currency: str,
                            column_map: dict[str, str] | None = None, date_order: str | None = None,
                            source: str = "file", source_label: str | None = None) -> Dataset:
    from ..fingerprint import file_sha256
    gl = read_gl(gl_data, gl_name, period_start=period_start, period_end=period_end, jurisdiction=jurisdiction, tz=tz,
                 column_map=column_map, date_order=date_order)
    tb_rows: list[TBFileRow] | None = None
    tb_problems: list[str] = []
    has_opening = False
    if tb_data is not None:
        tb_rows, tb_problems, has_opening = read_tb_file(tb_data, tb_name or "trial balance")
    accounts, tb_keys, ap = build_accounts(gl, tb_rows)
    for j in gl.journals:  # every journal line account must exist
        for ln in j.lines:
            accounts.setdefault(ln.account, Account(ln.account, ln.account, "", "", guess_class(ln.account), "guessed"))
    tb: list[TBRow] | None = None
    if tb_rows is not None:
        tb = [TBRow(tb_keys[str(i)], r.opening if has_opening else None, r.closing) for i, r in enumerate(tb_rows)]
    total = len(gl.journals)
    caps = {
        "entry_date": presence_capability(sum(1 for j in gl.journals if j.entry_date), total, gl.entry_col),
        "users": presence_capability(sum(1 for j in gl.journals if j.entered_by), total, gl.users_col),
        "document_date": presence_capability(sum(1 for j in gl.journals if j.document_date), total, gl.doc_date_col),
        "manual_flag": presence_capability(sum(1 for j in gl.journals if j.manual is not None), total, gl.manual_col),
        "voucher_flags": "no",
        "account_classes": "yes",
    }
    problems = list(gl.problems) + tb_problems + ap + gl.notes
    if any(a.cls_source == "guessed" for a in accounts.values()):
        problems.append("Some account classes were guessed from account names; check them before running the tests.")
    label = source_label or ("files " + ", ".join(n for n in (gl_name, tb_name) if n))
    files = [{"name": gl_name, "sha256": file_sha256(gl_data), "bytes": len(gl_data)}]
    if tb_data is not None and tb_name:
        files.append({"name": tb_name, "sha256": file_sha256(tb_data), "bytes": len(tb_data)})
    return Dataset(source=source, source_label=label, period_start=period_start, period_end=period_end,
                   currency=currency, accounts=accounts, journals=gl.journals, trial_balance=tb, capabilities=caps,
                   load_problems=problems, rejected_rows=gl.rejected, rejected_total=gl.rejected_total,
                   outside_period=gl.outside_period, files=files, timezone=tz)
