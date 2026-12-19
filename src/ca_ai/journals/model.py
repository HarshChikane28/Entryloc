"""The data model for journal testing. Money is Decimal, signed debit-positive wherever one number is needed."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal

ACCOUNT_CLASSES = ("cash", "receivable", "payable", "revenue", "expense", "asset", "liability", "equity", "tax",
                   "suspense", "other")
BASE_TYPES = ("journal", "sales", "purchase", "receipt", "payment", "contra", "credit_note", "debit_note", "other")
CAPABILITIES = ("entry_date", "users", "document_date", "manual_flag", "voucher_flags", "account_classes")
ZERO = Decimal("0.00")
MAX_FILE_BYTES = 100 * 1024 * 1024
MAX_FILE_ROWS = 2_000_000
MAX_PERIOD_DAYS = 3660
MAX_LISTED_REJECTED = 200


class JournalFileError(ValueError):
    """A file or a request can't be used for journal testing. `status` is the HTTP status the API answers with."""

    def __init__(self, message: str, status: int = 400, problems: list[str] | None = None):
        super().__init__(message)
        self.status = status
        self.problems = list(problems or [])


@dataclass(frozen=True)
class Account:
    key: str                     # unique in the run: Tally ledger name; QBO account Id; file account code (else name)
    name: str
    code: str = ""
    group: str = ""              # Tally parent group / QBO AccountType+SubType / file type text
    cls: str = "other"
    cls_source: str = "source"   # source | guessed | user


@dataclass
class Line:
    line_no: int                 # 1..n within the journal, in source order
    account: str                 # Account.key
    debit: Decimal               # >= 0
    credit: Decimal              # >= 0
    description: str = ""


@dataclass
class Journal:
    key: str
    number: str
    jtype: str
    base_type: str
    manual: bool | None          # None: the source can't tell
    posting_date: date
    entry_date: date | None
    document_date: date | None
    document_ref: str
    entered_by: str | None       # None: the source has no user field; "": blank in a source that has one
    modified_by: str | None
    modified_at: datetime | None
    narration: str
    flags: frozenset
    lines: list[Line]
    source_ref: str = ""

    @property
    def value(self) -> Decimal:
        return sum((ln.debit for ln in self.lines), ZERO)

    @property
    def credits(self) -> Decimal:
        return sum((ln.credit for ln in self.lines), ZERO)

    @property
    def balanced(self) -> bool:
        return self.value == self.credits


@dataclass
class TBRow:
    account: str                 # Account.key
    opening: Decimal | None      # at the period start, debit-positive
    closing: Decimal             # at the period end, debit-positive


@dataclass
class Dataset:
    source: str                  # tally | quickbooks | file | sample
    source_label: str
    period_start: date
    period_end: date
    currency: str
    accounts: dict[str, Account]
    journals: list[Journal]
    trial_balance: list[TBRow] | None
    capabilities: dict[str, str]
    load_problems: list[str] = field(default_factory=list)
    rejected_rows: list[str] = field(default_factory=list)   # capped at MAX_LISTED_REJECTED
    rejected_total: int = 0                                  # all of them, counted
    outside_period: int = 0
    files: list[dict] = field(default_factory=list)          # {name, sha256, bytes}
    timezone: str = "UTC"

    def by_key(self) -> dict[str, Journal]:
        return {j.key: j for j in self.journals}


def presence_capability(present: int, total: int, provided: bool = True) -> str:
    """yes if the field is on at least 95% of the journals, no if on under 5%, otherwise partial."""
    if total == 0:
        return "yes" if provided else "no"
    share = present / total
    if share >= 0.95:
        return "yes"
    if share < 0.05:
        return "no"
    return "partial"


def population(journals: list[Journal], include_flagged: bool = False) -> list[Journal]:
    """The journals the tests and the completeness check work on: cancelled and optional vouchers are left out."""
    if include_flagged:
        return list(journals)
    return [j for j in journals if not ({"cancelled", "optional"} & j.flags)]


def sort_journals(journals: list[Journal]) -> list[Journal]:
    return sorted(journals, key=lambda j: (j.posting_date, j.key))


def fy_start_for(d: date, month: int, day: int = 1) -> date:
    """The first day of the financial year that contains d, for a year that starts on month/day."""
    try:
        start = date(d.year, month, day)
    except ValueError:  # 29 February
        start = date(d.year, month, 28)
    return start if d >= start else date(d.year - 1, month, min(day, 28) if month == 2 else day)
