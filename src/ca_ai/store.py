"""SQLite storage on this PC: companies, ledger lists, statement batches and the teaching memory.

Encryption at rest comes in Phase 5 of the build plan. Money is stored as text so it stays exact.
"""
from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import date, datetime, timezone
from decimal import Decimal
from pathlib import Path
from typing import Iterator, Sequence

from .ledgers import Ledger
from .statements import StatementLine

SCHEMA = """
PRAGMA journal_mode = WAL;
CREATE TABLE IF NOT EXISTS companies (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL,
    tally_company TEXT NOT NULL,
    shadow_company TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS ledgers (
    company_id INTEGER NOT NULL REFERENCES companies(id),
    name TEXT NOT NULL,
    grp TEXT NOT NULL DEFAULT '',
    PRIMARY KEY (company_id, name)
);
CREATE TABLE IF NOT EXISTS batches (
    id INTEGER PRIMARY KEY,
    company_id INTEGER NOT NULL REFERENCES companies(id),
    bank_ledger TEXT NOT NULL,
    source_file TEXT NOT NULL,
    status TEXT NOT NULL,
    import_problems TEXT NOT NULL DEFAULT '[]',
    created_at TEXT NOT NULL,
    approved_by TEXT,
    approved_at TEXT,
    shadow_result TEXT,
    live_result TEXT
);
CREATE TABLE IF NOT EXISTS lines (
    batch_id INTEGER NOT NULL REFERENCES batches(id),
    line_no INTEGER NOT NULL,
    date TEXT NOT NULL,
    narration TEXT NOT NULL,
    debit TEXT NOT NULL,
    credit TEXT NOT NULL,
    balance TEXT,
    reference TEXT NOT NULL DEFAULT '',
    ledger TEXT,
    proposed_ledger TEXT,
    source TEXT NOT NULL DEFAULT 'pending',
    needs_review INTEGER NOT NULL DEFAULT 1,
    reason TEXT NOT NULL DEFAULT '',
    reviewed_by TEXT,
    reviewed_at TEXT,
    PRIMARY KEY (batch_id, line_no)
);
CREATE TABLE IF NOT EXISTS rules (
    company_id INTEGER NOT NULL REFERENCES companies(id),
    key TEXT NOT NULL,
    drcr TEXT NOT NULL,
    ledger TEXT NOT NULL,
    confirmations INTEGER NOT NULL,
    status TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (company_id, key, drcr)
);
CREATE TABLE IF NOT EXISTS examples (
    id INTEGER PRIMARY KEY,
    company_id INTEGER NOT NULL REFERENCES companies(id),
    narration TEXT NOT NULL,
    drcr TEXT NOT NULL,
    amount TEXT NOT NULL,
    ledger TEXT NOT NULL,
    reviewer TEXT NOT NULL,
    was_correction INTEGER NOT NULL,
    note TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);
"""

BATCH_COLUMNS = {"status", "approved_by", "approved_at", "shadow_result", "live_result"}


def now_utc() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class NotFound(KeyError):
    pass


@dataclass
class Company:
    id: int
    name: str
    tally_company: str
    shadow_company: str
    created_at: str


@dataclass
class Batch:
    id: int
    company_id: int
    bank_ledger: str
    source_file: str
    status: str  # mapping → proposed → shadow_posted → approved → posted (or post_failed)
    import_problems: list[str]
    created_at: str
    approved_by: str | None
    approved_at: str | None
    shadow_result: dict | None
    live_result: dict | None


@dataclass
class BatchLine:
    batch_id: int
    line_no: int
    date: date
    narration: str
    debit: Decimal
    credit: Decimal
    balance: Decimal | None
    reference: str
    ledger: str | None
    proposed_ledger: str | None  # what the AI (or a rule) proposed, kept after a CA changes it
    source: str                  # pending | rule | model | none
    needs_review: bool
    reason: str
    reviewed_by: str | None
    reviewed_at: str | None

    @property
    def drcr(self) -> str:
        return "Dr" if self.debit > 0 else "Cr"

    @property
    def amount(self) -> Decimal:
        return self.debit if self.debit > 0 else self.credit

    def to_statement_line(self) -> StatementLine:
        return StatementLine(self.line_no, self.date, self.narration, self.debit, self.credit,
                             self.balance, self.reference)


def _json_or_none(text: str | None):
    return json.loads(text) if text else None


class Store:
    def __init__(self, path: Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.connect() as conn:
            conn.executescript(SCHEMA)

    @contextmanager
    def connect(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(self.path, timeout=30)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        try:
            yield conn
            conn.commit()
        except BaseException:
            conn.rollback()
            raise
        finally:
            conn.close()

    # ---- companies
    def create_company(self, name: str, tally_company: str, shadow_company: str) -> Company:
        created = now_utc()
        with self.connect() as conn:
            cur = conn.execute("INSERT INTO companies (name, tally_company, shadow_company, created_at) VALUES (?, ?, ?, ?)",
                               (name, tally_company, shadow_company, created))
            return Company(cur.lastrowid, name, tally_company, shadow_company, created)

    def get_company(self, company_id: int) -> Company:
        with self.connect() as conn:
            row = conn.execute("SELECT * FROM companies WHERE id = ?", (company_id,)).fetchone()
        if row is None:
            raise NotFound(f"company {company_id}")
        return Company(**dict(row))

    def list_companies(self) -> list[Company]:
        with self.connect() as conn:
            return [Company(**dict(r)) for r in conn.execute("SELECT * FROM companies ORDER BY id")]

    # ---- ledgers
    def set_ledgers(self, company_id: int, ledgers: Sequence[Ledger]) -> int:
        with self.connect() as conn:
            conn.execute("DELETE FROM ledgers WHERE company_id = ?", (company_id,))
            conn.executemany("INSERT INTO ledgers (company_id, name, grp) VALUES (?, ?, ?)",
                             [(company_id, led.name, led.group) for led in ledgers])
        return len(ledgers)

    def get_ledgers(self, company_id: int) -> list[Ledger]:
        with self.connect() as conn:
            rows = conn.execute("SELECT name, grp FROM ledgers WHERE company_id = ? ORDER BY name COLLATE NOCASE",
                                (company_id,)).fetchall()
        return [Ledger(r["name"], r["grp"]) for r in rows]

    # ---- batches
    def create_batch(self, company_id: int, bank_ledger: str, source_file: str, problems: Sequence[str],
                     lines: Sequence[StatementLine]) -> int:
        with self.connect() as conn:
            cur = conn.execute(
                "INSERT INTO batches (company_id, bank_ledger, source_file, status, import_problems, created_at) "
                "VALUES (?, ?, ?, 'mapping', ?, ?)",
                (company_id, bank_ledger, source_file, json.dumps(list(problems), ensure_ascii=False), now_utc()))
            batch_id = cur.lastrowid
            conn.executemany(
                "INSERT INTO lines (batch_id, line_no, date, narration, debit, credit, balance, reference) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                [(batch_id, ln.line_no, ln.date.isoformat(), ln.narration, str(ln.debit), str(ln.credit),
                  None if ln.balance is None else str(ln.balance), ln.reference) for ln in lines])
        return batch_id

    def get_batch(self, batch_id: int) -> Batch:
        with self.connect() as conn:
            row = conn.execute("SELECT * FROM batches WHERE id = ?", (batch_id,)).fetchone()
        if row is None:
            raise NotFound(f"batch {batch_id}")
        data = dict(row)
        data["import_problems"] = json.loads(data["import_problems"])
        data["shadow_result"] = _json_or_none(data["shadow_result"])
        data["live_result"] = _json_or_none(data["live_result"])
        return Batch(**data)

    def list_batches(self, company_id: int) -> list[Batch]:
        with self.connect() as conn:
            ids = [r["id"] for r in conn.execute("SELECT id FROM batches WHERE company_id = ? ORDER BY id DESC",
                                                   (company_id,))]
        return [self.get_batch(i) for i in ids]

    def update_batch(self, batch_id: int, **fields) -> None:
        unknown = set(fields) - BATCH_COLUMNS
        if unknown:
            raise ValueError(f"can't update {sorted(unknown)}")
        values = [json.dumps(v, ensure_ascii=False, default=str) if isinstance(v, dict) else v for v in fields.values()]
        with self.connect() as conn:
            conn.execute(f"UPDATE batches SET {', '.join(f'{k} = ?' for k in fields)} WHERE id = ?",
                         (*values, batch_id))

    # ---- lines
    @staticmethod
    def _line(row: sqlite3.Row) -> BatchLine:
        return BatchLine(
            batch_id=row["batch_id"], line_no=row["line_no"], date=date.fromisoformat(row["date"]),
            narration=row["narration"], debit=Decimal(row["debit"]), credit=Decimal(row["credit"]),
            balance=None if row["balance"] is None else Decimal(row["balance"]), reference=row["reference"],
            ledger=row["ledger"], proposed_ledger=row["proposed_ledger"], source=row["source"],
            needs_review=bool(row["needs_review"]), reason=row["reason"], reviewed_by=row["reviewed_by"],
            reviewed_at=row["reviewed_at"])

    def get_lines(self, batch_id: int) -> list[BatchLine]:
        with self.connect() as conn:
            rows = conn.execute("SELECT * FROM lines WHERE batch_id = ? ORDER BY line_no", (batch_id,)).fetchall()
        return [self._line(r) for r in rows]

    def get_line(self, batch_id: int, line_no: int) -> BatchLine:
        with self.connect() as conn:
            row = conn.execute("SELECT * FROM lines WHERE batch_id = ? AND line_no = ?", (batch_id, line_no)).fetchone()
        if row is None:
            raise NotFound(f"line {line_no} of batch {batch_id}")
        return self._line(row)

    def set_mapping(self, batch_id: int, line_no: int, ledger: str | None, source: str, needs_review: bool,
                    reason: str) -> None:
        with self.connect() as conn:
            conn.execute("UPDATE lines SET ledger = ?, proposed_ledger = ?, source = ?, needs_review = ?, reason = ? "
                         "WHERE batch_id = ? AND line_no = ?",
                         (ledger, ledger, source, int(needs_review), reason, batch_id, line_no))

    def set_review(self, batch_id: int, line_no: int, ledger: str, reviewer: str) -> None:
        with self.connect() as conn:
            conn.execute("UPDATE lines SET ledger = ?, reviewed_by = ?, reviewed_at = ? WHERE batch_id = ? AND line_no = ?",
                         (ledger, reviewer, now_utc(), batch_id, line_no))
