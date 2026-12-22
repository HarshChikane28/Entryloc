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
from .narration import narration_key
from .statements import StatementLine

SCHEMA = """
PRAGMA journal_mode = WAL;
CREATE TABLE IF NOT EXISTS companies (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL,
    tally_company TEXT NOT NULL,
    shadow_company TEXT NOT NULL,
    created_at TEXT NOT NULL,
    voucher_numbering TEXT NOT NULL DEFAULT 'next_free',
    software TEXT NOT NULL DEFAULT 'tally',
    quickbooks_realm TEXT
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
    voucher_number TEXT,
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
CREATE TABLE IF NOT EXISTS new_ledgers (
    id INTEGER PRIMARY KEY,
    company_id INTEGER NOT NULL REFERENCES companies(id),
    name TEXT NOT NULL,
    grp TEXT NOT NULL,
    details TEXT NOT NULL DEFAULT '{}',
    status TEXT NOT NULL,
    source TEXT NOT NULL,
    proposed_by TEXT NOT NULL,
    reason TEXT NOT NULL DEFAULT '',
    batch_id INTEGER,
    line_no INTEGER,
    approved_by TEXT,
    approved_at TEXT,
    shadow_result TEXT,
    live_result TEXT,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS jobs (
    id INTEGER PRIMARY KEY,
    company_id INTEGER NOT NULL REFERENCES companies(id),
    kind TEXT NOT NULL,
    source_file TEXT NOT NULL,
    status TEXT NOT NULL,
    model TEXT NOT NULL DEFAULT '',
    report TEXT,
    live_result TEXT,
    error TEXT,
    approved_by TEXT,
    approved_at TEXT,
    created_at TEXT NOT NULL,
    finished_at TEXT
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

-- Audit mode (journal testing). A run's journals, lines and trial balance are written once, at load, and never changed.
CREATE TABLE IF NOT EXISTS jt_runs (
  id INTEGER PRIMARY KEY, company_id INTEGER REFERENCES companies(id), client_label TEXT NOT NULL,
  source TEXT NOT NULL, source_label TEXT NOT NULL, tb_source TEXT NOT NULL DEFAULT '',
  period_start TEXT NOT NULL, period_end TEXT NOT NULL, jurisdiction TEXT NOT NULL,
  params TEXT NOT NULL DEFAULT '{}', status TEXT NOT NULL,
  progress TEXT NOT NULL DEFAULT '{}', capabilities TEXT NOT NULL DEFAULT '{}',
  load_problems TEXT NOT NULL DEFAULT '[]', rejected_rows TEXT NOT NULL DEFAULT '[]', counts TEXT NOT NULL DEFAULT '{}',
  completeness TEXT NOT NULL DEFAULT '{}', completeness_status TEXT NOT NULL DEFAULT 'not_checked',
  override_reason TEXT, override_by TEXT, override_at TEXT,
  input_fingerprint TEXT, results_fingerprint TEXT, rules_version TEXT NOT NULL, engine_version TEXT NOT NULL,
  explain_status TEXT NOT NULL DEFAULT 'idle', explain_progress TEXT NOT NULL DEFAULT '{}',
  is_sample INTEGER NOT NULL DEFAULT 0, sample_variant TEXT, files TEXT NOT NULL DEFAULT '[]',
  created_by TEXT NOT NULL, created_at TEXT NOT NULL, tested_at TEXT, tested_by TEXT, error TEXT);
CREATE TABLE IF NOT EXISTS jt_accounts (run_id INTEGER NOT NULL REFERENCES jt_runs(id), akey TEXT NOT NULL, name TEXT NOT NULL,
  code TEXT NOT NULL DEFAULT '', grp TEXT NOT NULL DEFAULT '', cls TEXT NOT NULL, cls_source TEXT NOT NULL, PRIMARY KEY (run_id, akey));
CREATE TABLE IF NOT EXISTS jt_journals (run_id INTEGER NOT NULL, jkey TEXT NOT NULL, number TEXT, jtype TEXT, base_type TEXT,
  manual INTEGER, posting_date TEXT NOT NULL, entry_date TEXT, document_date TEXT, document_ref TEXT, entered_by TEXT,
  modified_by TEXT, modified_at TEXT, narration TEXT, flags TEXT NOT NULL DEFAULT '[]', value TEXT NOT NULL,
  balanced INTEGER NOT NULL, source_ref TEXT, PRIMARY KEY (run_id, jkey));
CREATE INDEX IF NOT EXISTS jt_journals_date ON jt_journals(run_id, posting_date);
CREATE TABLE IF NOT EXISTS jt_lines (run_id INTEGER NOT NULL, jkey TEXT NOT NULL, line_no INTEGER NOT NULL, account TEXT NOT NULL,
  debit TEXT NOT NULL, credit TEXT NOT NULL, description TEXT NOT NULL DEFAULT '', PRIMARY KEY (run_id, jkey, line_no));
CREATE TABLE IF NOT EXISTS jt_tb (run_id INTEGER NOT NULL, akey TEXT NOT NULL, opening TEXT, closing TEXT, movement_dr TEXT NOT NULL,
  movement_cr TEXT NOT NULL, rebuilt TEXT NOT NULL, diff TEXT NOT NULL, ties INTEGER NOT NULL, in_tb INTEGER NOT NULL,
  PRIMARY KEY (run_id, akey));
CREATE TABLE IF NOT EXISTS jt_results (run_id INTEGER NOT NULL, test_id TEXT NOT NULL, status TEXT NOT NULL, reason TEXT NOT NULL DEFAULT '',
  basis TEXT NOT NULL DEFAULT '', population_count INTEGER NOT NULL, population_value TEXT NOT NULL, exception_count INTEGER NOT NULL,
  exception_value TEXT NOT NULL, params TEXT NOT NULL, PRIMARY KEY (run_id, test_id));
CREATE TABLE IF NOT EXISTS jt_exceptions (id INTEGER PRIMARY KEY, run_id INTEGER NOT NULL, test_id TEXT NOT NULL, jkey TEXT,
  subject TEXT NOT NULL, facts TEXT NOT NULL, value TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS jt_exceptions_run ON jt_exceptions(run_id, test_id);
CREATE TABLE IF NOT EXISTS jt_explanations (run_id INTEGER NOT NULL, jkey TEXT NOT NULL, tests_signature TEXT NOT NULL,
  status TEXT NOT NULL, reason TEXT NOT NULL DEFAULT '', evidence TEXT NOT NULL DEFAULT '', problem TEXT NOT NULL DEFAULT '',
  model TEXT, prompt_sha256 TEXT, created_at TEXT NOT NULL, PRIMARY KEY (run_id, jkey));

-- GST/VAT reconciliation. A run's items are written when it is matched; only decisions and AI text change after.
CREATE TABLE IF NOT EXISTS recon_runs (
  id INTEGER PRIMARY KEY, company_id INTEGER REFERENCES companies(id), client_label TEXT NOT NULL,
  kind TEXT NOT NULL, period_label TEXT NOT NULL, period_start TEXT, period_end TEXT, params TEXT NOT NULL DEFAULT '{}',
  sources TEXT NOT NULL DEFAULT '[]', status TEXT NOT NULL,
  progress TEXT NOT NULL DEFAULT '{}', summary TEXT NOT NULL DEFAULT '{}', problems TEXT NOT NULL DEFAULT '[]',
  input_fingerprint TEXT, results_fingerprint TEXT, engine_version TEXT NOT NULL, recon_version TEXT NOT NULL,
  explain_status TEXT NOT NULL DEFAULT 'idle', explain_progress TEXT NOT NULL DEFAULT '{}',
  is_sample INTEGER NOT NULL DEFAULT 0, created_by TEXT NOT NULL, created_at TEXT NOT NULL, error TEXT);
CREATE TABLE IF NOT EXISTS recon_items (
  run_id INTEGER NOT NULL REFERENCES recon_runs(id), item_no INTEGER NOT NULL, bucket TEXT NOT NULL,
  books TEXT, other TEXT, diffs TEXT NOT NULL DEFAULT '{}', flags TEXT NOT NULL DEFAULT '[]',
  itc_at_risk TEXT NOT NULL DEFAULT '0.00', reason TEXT NOT NULL DEFAULT '',
  decision TEXT, decided_by TEXT, decided_at TEXT, decision_note TEXT NOT NULL DEFAULT '',
  explanation TEXT NOT NULL DEFAULT '', note_paragraph TEXT NOT NULL DEFAULT '', ai_status TEXT NOT NULL DEFAULT 'pending',
  ai_problem TEXT NOT NULL DEFAULT '', PRIMARY KEY (run_id, item_no));
"""

BATCH_COLUMNS = {"status", "approved_by", "approved_at", "shadow_result", "live_result"}
JOB_COLUMNS = {"status", "report", "live_result", "error", "approved_by", "approved_at", "finished_at"}
NEW_LEDGER_COLUMNS = {"name", "grp", "details", "status", "reason", "approved_by", "approved_at",
                      "shadow_result", "live_result"}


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
    voucher_numbering: str = "next_free"  # see numbering.py
    software: str = "tally"                # "tally" or "quickbooks": the books this client keeps
    quickbooks_realm: str | None = None    # the QuickBooks company id, for QuickBooks clients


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
class Job:
    id: int
    company_id: int
    kind: str           # tally_sheet
    source_file: str
    status: str         # running → copy_posted → approved → posted (or failed / post_failed)
    model: str
    report: dict | None
    live_result: dict | None
    error: str | None
    approved_by: str | None
    approved_at: str | None
    created_at: str
    finished_at: str | None


@dataclass
class NewLedger:
    id: int
    company_id: int
    name: str
    grp: str
    details: dict
    status: str        # proposed → approved → created (in the live books); or rejected
    source: str        # ca | model
    proposed_by: str
    reason: str
    batch_id: int | None
    line_no: int | None
    approved_by: str | None
    approved_at: str | None
    shadow_result: dict | None
    live_result: dict | None
    created_at: str

    @property
    def ledger(self) -> Ledger:
        return Ledger(self.name, self.grp)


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
    voucher_number: str | None = None  # given at the shadow post (numbering.py)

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


def _rekey_rules(conn: sqlite3.Connection) -> None:
    """Rules learned before 2026-12-22 kept month names in their key ('...BILL OCT'), so the same bill next month
    wasn't recognised. Works each key out again; rules that now share a key are merged: the same ledger adds up the
    confirmations, different ledgers (or a conflict already) make the merged rule a conflict, as learning would."""
    rows = [dict(r) for r in conn.execute("SELECT company_id, key, drcr, ledger, confirmations, status, updated_at FROM rules")]
    groups: dict[tuple, list[dict]] = {}
    for r in rows:
        groups.setdefault((r["company_id"], narration_key(r["key"]), r["drcr"]), []).append(r)
    for (company_id, key, drcr), rs in groups.items():
        if len(rs) == 1 and rs[0]["key"] == key:
            continue
        latest = max(rs, key=lambda r: r["updated_at"])
        agree = len({r["ledger"] for r in rs}) == 1 and all(r["status"] == "active" for r in rs)
        for r in rs:
            conn.execute("DELETE FROM rules WHERE company_id = ? AND key = ? AND drcr = ?", (company_id, r["key"], drcr))
        conn.execute("INSERT INTO rules (company_id, key, drcr, ledger, confirmations, status, updated_at) "
                     "VALUES (?, ?, ?, ?, ?, ?, ?)",
                     (company_id, key, drcr, latest["ledger"], sum(r["confirmations"] for r in rs) if agree else 1,
                      "active" if agree else "conflict", latest["updated_at"]))


class Store:
    def __init__(self, path: Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.connect() as conn:
            conn.executescript(SCHEMA)
            # Databases made before 2026-11-16 lack these columns.
            # Databases made before 2026-12-17 lack software and quickbooks_realm (every client was a Tally client).
            for table, column, ddl in (("companies", "voucher_numbering", "TEXT NOT NULL DEFAULT 'next_free'"),
                                       ("lines", "voucher_number", "TEXT"),
                                       ("companies", "software", "TEXT NOT NULL DEFAULT 'tally'"),
                                       ("companies", "quickbooks_realm", "TEXT")):
                if column not in {r["name"] for r in conn.execute(f"PRAGMA table_info({table})")}:
                    conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {ddl}")
            _rekey_rules(conn)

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
    def create_company(self, name: str, tally_company: str, shadow_company: str, software: str = "tally",
                       quickbooks_realm: str | None = None) -> Company:
        created = now_utc()
        with self.connect() as conn:
            cur = conn.execute("INSERT INTO companies (name, tally_company, shadow_company, created_at, software, "
                               "quickbooks_realm) VALUES (?, ?, ?, ?, ?, ?)",
                               (name, tally_company, shadow_company, created, software, quickbooks_realm))
            return Company(cur.lastrowid, name, tally_company, shadow_company, created, "next_free", software,
                           quickbooks_realm)

    def get_company(self, company_id: int) -> Company:
        with self.connect() as conn:
            row = conn.execute("SELECT * FROM companies WHERE id = ?", (company_id,)).fetchone()
        if row is None:
            raise NotFound(f"company {company_id}")
        return Company(**dict(row))

    def set_voucher_numbering(self, company_id: int, choice: str) -> None:
        with self.connect() as conn:
            conn.execute("UPDATE companies SET voucher_numbering = ? WHERE id = ?", (choice, company_id))

    def set_voucher_numbers(self, batch_id: int, numbers: dict[int, str | None]) -> None:
        with self.connect() as conn:
            conn.executemany("UPDATE lines SET voucher_number = ? WHERE batch_id = ? AND line_no = ?",
                             [(num, batch_id, line_no) for line_no, num in numbers.items()])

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

    def add_ledger(self, company_id: int, ledger: Ledger) -> None:
        with self.connect() as conn:
            conn.execute("INSERT OR REPLACE INTO ledgers (company_id, name, grp) VALUES (?, ?, ?)",
                         (company_id, ledger.name, ledger.group))

    # ---- new ledgers (proposed → approved → created)
    def create_new_ledger(self, company_id: int, name: str, grp: str, details: dict, status: str, source: str,
                          proposed_by: str, reason: str = "", batch_id: int | None = None,
                          line_no: int | None = None, approved_by: str | None = None) -> int:
        now = now_utc()
        with self.connect() as conn:
            cur = conn.execute(
                "INSERT INTO new_ledgers (company_id, name, grp, details, status, source, proposed_by, reason, "
                "batch_id, line_no, approved_by, approved_at, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (company_id, name, grp, json.dumps(details, ensure_ascii=False), status, source, proposed_by,
                 reason, batch_id, line_no, approved_by, now if approved_by else None, now))
            return cur.lastrowid

    @staticmethod
    def _new_ledger(row: sqlite3.Row) -> NewLedger:
        data = dict(row)
        data["details"] = json.loads(data["details"] or "{}")
        data["shadow_result"] = _json_or_none(data["shadow_result"])
        data["live_result"] = _json_or_none(data["live_result"])
        return NewLedger(**data)

    def get_new_ledger(self, new_id: int) -> NewLedger:
        with self.connect() as conn:
            row = conn.execute("SELECT * FROM new_ledgers WHERE id = ?", (new_id,)).fetchone()
        if row is None:
            raise NotFound(f"new ledger {new_id}")
        return self._new_ledger(row)

    def list_new_ledgers(self, company_id: int, statuses: Sequence[str] | None = None) -> list[NewLedger]:
        sql, args = "SELECT * FROM new_ledgers WHERE company_id = ?", [company_id]
        if statuses:
            sql += f" AND status IN ({', '.join('?' for _ in statuses)})"
            args += list(statuses)
        with self.connect() as conn:
            return [self._new_ledger(r) for r in conn.execute(sql + " ORDER BY id", args).fetchall()]

    def update_new_ledger(self, new_id: int, **fields) -> None:
        unknown = set(fields) - NEW_LEDGER_COLUMNS
        if unknown:
            raise ValueError(f"can't update {sorted(unknown)}")
        values = [json.dumps(v, ensure_ascii=False, default=str) if isinstance(v, (dict, list)) else v
                  for v in fields.values()]
        with self.connect() as conn:
            conn.execute(f"UPDATE new_ledgers SET {', '.join(f'{k} = ?' for k in fields)} WHERE id = ?",
                         (*values, new_id))

    def rename_line_ledger(self, company_id: int, old: str, new: str | None,
                           locked: Sequence[str] = ("approved", "posted", "post_failed")) -> int:
        """Point every line of the company's unlocked batches from ledger `old` to `new` (None clears it)."""
        with self.connect() as conn:
            cur = conn.execute(
                "UPDATE lines SET ledger = ? WHERE ledger = ? AND batch_id IN (SELECT id FROM batches WHERE "
                f"company_id = ? AND status NOT IN ({', '.join('?' for _ in locked)}))",
                (new, old, company_id, *locked))
            return cur.rowcount

    # ---- jobs (the model works a file into the copy company; the CA approves; the same entries go live)
    def create_job(self, company_id: int, kind: str, source_file: str, model: str) -> int:
        with self.connect() as conn:
            cur = conn.execute("INSERT INTO jobs (company_id, kind, source_file, status, model, created_at) "
                               "VALUES (?, ?, ?, 'running', ?, ?)", (company_id, kind, source_file, model, now_utc()))
            return cur.lastrowid

    def get_job(self, job_id: int) -> Job:
        with self.connect() as conn:
            row = conn.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
        if row is None:
            raise NotFound(f"job {job_id}")
        data = dict(row)
        data["report"] = _json_or_none(data["report"])
        data["live_result"] = _json_or_none(data["live_result"])
        return Job(**data)

    def list_jobs(self, company_id: int) -> list[Job]:
        with self.connect() as conn:
            ids = [r["id"] for r in conn.execute("SELECT id FROM jobs WHERE company_id = ? ORDER BY id DESC",
                                                   (company_id,))]
        return [self.get_job(i) for i in ids]

    def update_job(self, job_id: int, **fields) -> None:
        unknown = set(fields) - JOB_COLUMNS
        if unknown:
            raise ValueError(f"can't update {sorted(unknown)}")
        values = [json.dumps(v, ensure_ascii=False, default=str) if isinstance(v, (dict, list)) else v
                  for v in fields.values()]
        with self.connect() as conn:
            conn.execute(f"UPDATE jobs SET {', '.join(f'{k} = ?' for k in fields)} WHERE id = ?", (*values, job_id))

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
            reviewed_at=row["reviewed_at"], voucher_number=row["voucher_number"])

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
