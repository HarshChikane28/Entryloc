"""Database access for audit-mode runs (the jt_* tables). Money is stored as text so it stays exact."""
from __future__ import annotations

import json
from datetime import date, datetime
from decimal import Decimal
from typing import Iterable, Iterator, Sequence

from ..store import NotFound, Store, now_utc
from .completeness import Completeness
from .model import Account, Dataset, Journal, Line, TBRow
from .rules import TestResult

CHUNK = 5000
JSON_COLUMNS = ("params", "progress", "capabilities", "load_problems", "rejected_rows", "counts", "completeness",
                "explain_progress", "files")
RUN_COLUMNS = {
    "company_id", "client_label", "source", "source_label", "tb_source", "period_start", "period_end", "jurisdiction",
    "params", "status", "progress", "capabilities", "load_problems", "rejected_rows", "counts", "completeness",
    "completeness_status", "override_reason", "override_by", "override_at", "input_fingerprint", "results_fingerprint",
    "rules_version", "engine_version", "explain_status", "explain_progress", "is_sample", "sample_variant", "files",
    "created_by", "created_at", "tested_at", "tested_by", "error"}


def _chunks(items: Sequence, n: int = CHUNK) -> Iterator[Sequence]:
    for i in range(0, len(items), n):
        yield items[i:i + n]


def _dec(text: str | None) -> Decimal | None:
    return None if text is None else Decimal(text)


class JtRepo:
    def __init__(self, store: Store):
        self.store = store

    # ---- runs
    def create_run(self, **fields) -> int:
        unknown = set(fields) - RUN_COLUMNS
        if unknown:
            raise ValueError(f"unknown run fields {sorted(unknown)}")
        fields.setdefault("created_at", now_utc())
        values = [json.dumps(v, ensure_ascii=False, default=str) if k in JSON_COLUMNS else v for k, v in fields.items()]
        with self.store.connect() as conn:
            cur = conn.execute(f"INSERT INTO jt_runs ({', '.join(fields)}) VALUES ({', '.join('?' for _ in fields)})", values)
            return cur.lastrowid

    @staticmethod
    def _run(row) -> dict:
        data = dict(row)
        for c in JSON_COLUMNS:
            data[c] = json.loads(data[c]) if data.get(c) else ({} if c not in ("load_problems", "rejected_rows", "files") else [])
        data["is_sample"] = bool(data["is_sample"])
        return data

    def get_run(self, run_id: int) -> dict:
        try:
            with self.store.connect() as conn:
                row = conn.execute("SELECT * FROM jt_runs WHERE id = ?", (run_id,)).fetchone()
        except OverflowError:  # an id too big for SQLite's INTEGER can't exist
            row = None
        if row is None:
            raise NotFound(f"audit run {run_id}")
        return self._run(row)

    def list_runs(self, company_id: int | None = None) -> list[dict]:
        sql, args = "SELECT * FROM jt_runs", []
        if company_id is not None:
            sql += " WHERE company_id = ? OR is_sample = 1"
            args.append(company_id)
        try:
            with self.store.connect() as conn:
                return [self._run(r) for r in conn.execute(sql + " ORDER BY id DESC", args).fetchall()]
        except OverflowError:  # no company has an id that big
            return []

    def update_run(self, run_id: int, **fields) -> None:
        unknown = set(fields) - RUN_COLUMNS
        if unknown:
            raise ValueError(f"can't update {sorted(unknown)}")
        values = [json.dumps(v, ensure_ascii=False, default=str) if k in JSON_COLUMNS else v for k, v in fields.items()]
        with self.store.connect() as conn:
            conn.execute(f"UPDATE jt_runs SET {', '.join(f'{k} = ?' for k in fields)} WHERE id = ?", (*values, run_id))

    def find_duplicate(self, company_id: int | None, input_fingerprint: str | None, file_hashes: list[str],
                       client_label: str | None = None) -> int | None:
        """A non-sample run of the same client with the same books or the same files. Without a company the client is
        the typed label, so two clients that happen to upload identical files are not duplicates of each other."""
        with self.store.connect() as conn:
            if company_id is not None:
                rows = conn.execute("SELECT id, input_fingerprint, files FROM jt_runs WHERE is_sample = 0 AND status != 'failed' "
                                    "AND company_id = ? ORDER BY id DESC", (company_id,)).fetchall()
            else:
                rows = conn.execute("SELECT id, input_fingerprint, files FROM jt_runs WHERE is_sample = 0 AND status != 'failed' "
                                    "AND company_id IS NULL AND client_label = ? ORDER BY id DESC",
                                    ((client_label or "").strip(),)).fetchall()
        wanted = sorted(file_hashes)
        for r in rows:
            if input_fingerprint and r["input_fingerprint"] == input_fingerprint:
                return r["id"]
            have = sorted(f["sha256"] for f in json.loads(r["files"] or "[]"))
            if wanted and have == wanted:
                return r["id"]
        return None

    def stale_loading(self) -> list[int]:
        with self.store.connect() as conn:
            return [r["id"] for r in conn.execute("SELECT id FROM jt_runs WHERE status = 'loading'").fetchall()]

    def stale_explaining(self) -> list[int]:
        with self.store.connect() as conn:
            return [r["id"] for r in conn.execute("SELECT id FROM jt_runs WHERE explain_status = 'running'").fetchall()]

    # ---- the books, written once
    def save_dataset(self, run_id: int, ds: Dataset, comp: Completeness) -> None:
        with self.store.connect() as conn:
            conn.executemany("INSERT INTO jt_accounts (run_id, akey, name, code, grp, cls, cls_source) VALUES (?, ?, ?, ?, ?, ?, ?)",
                             [(run_id, a.key, a.name, a.code, a.group, a.cls, a.cls_source) for a in ds.accounts.values()])
            for chunk in _chunks(ds.journals):
                conn.executemany(
                    "INSERT INTO jt_journals (run_id, jkey, number, jtype, base_type, manual, posting_date, entry_date, "
                    "document_date, document_ref, entered_by, modified_by, modified_at, narration, flags, value, balanced, "
                    "source_ref) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    [(run_id, j.key, j.number, j.jtype, j.base_type, None if j.manual is None else int(j.manual),
                      j.posting_date.isoformat(), j.entry_date.isoformat() if j.entry_date else None,
                      j.document_date.isoformat() if j.document_date else None, j.document_ref, j.entered_by,
                      j.modified_by, j.modified_at.isoformat() if j.modified_at else None, j.narration,
                      json.dumps(sorted(j.flags)), str(j.value), int(j.balanced), j.source_ref) for j in chunk])
            lines = [(run_id, j.key, ln.line_no, ln.account, str(ln.debit), str(ln.credit), ln.description)
                     for j in ds.journals for ln in j.lines]
            for chunk in _chunks(lines):
                conn.executemany("INSERT INTO jt_lines (run_id, jkey, line_no, account, debit, credit, description) "
                                 "VALUES (?, ?, ?, ?, ?, ?, ?)", chunk)
            conn.executemany(
                "INSERT INTO jt_tb (run_id, akey, opening, closing, movement_dr, movement_cr, rebuilt, diff, ties, in_tb) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                [(run_id, t.account, None if t.opening is None else str(t.opening), str(t.tb_closing), str(t.movement_dr),
                  str(t.movement_cr), str(t.rebuilt), str(t.diff), int(t.ties), int(t.in_tb)) for t in comp.accounts])
            # trial-balance rows for accounts the journals never touch are kept by the tie rows above (every TB account has one)

    def load_dataset(self, run_id: int) -> Dataset:
        run = self.get_run(run_id)
        with self.store.connect() as conn:
            accts = conn.execute("SELECT * FROM jt_accounts WHERE run_id = ? ORDER BY akey", (run_id,)).fetchall()
            jrows = conn.execute("SELECT * FROM jt_journals WHERE run_id = ? ORDER BY posting_date, jkey", (run_id,)).fetchall()
            lrows = conn.execute("SELECT jkey, line_no, account, debit, credit, description FROM jt_lines WHERE run_id = ? "
                                 "ORDER BY jkey, line_no", (run_id,)).fetchall()
            tbrows = conn.execute("SELECT akey, opening, closing, in_tb FROM jt_tb WHERE run_id = ?", (run_id,)).fetchall()
        lines: dict[str, list[Line]] = {}
        for r in lrows:
            lines.setdefault(r["jkey"], []).append(Line(r["line_no"], r["account"], Decimal(r["debit"]), Decimal(r["credit"]),
                                                        r["description"]))
        journals = [Journal(
            key=r["jkey"], number=r["number"] or "", jtype=r["jtype"] or "", base_type=r["base_type"] or "other",
            manual=None if r["manual"] is None else bool(r["manual"]), posting_date=date.fromisoformat(r["posting_date"]),
            entry_date=date.fromisoformat(r["entry_date"]) if r["entry_date"] else None,
            document_date=date.fromisoformat(r["document_date"]) if r["document_date"] else None,
            document_ref=r["document_ref"] or "", entered_by=r["entered_by"], modified_by=r["modified_by"],
            modified_at=datetime.fromisoformat(r["modified_at"]) if r["modified_at"] else None,
            narration=r["narration"] or "", flags=frozenset(json.loads(r["flags"])), lines=lines.get(r["jkey"], []),
            source_ref=r["source_ref"] or "") for r in jrows]
        tb = [TBRow(r["akey"], _dec(r["opening"]), Decimal(r["closing"])) for r in tbrows if r["in_tb"]]
        meta = run["params"].get("_load", {})
        return Dataset(
            source=run["source"], source_label=run["source_label"], period_start=date.fromisoformat(run["period_start"]),
            period_end=date.fromisoformat(run["period_end"]), currency=meta.get("currency", ""),
            accounts={a["akey"]: Account(a["akey"], a["name"], a["code"], a["grp"], a["cls"], a["cls_source"]) for a in accts},
            journals=journals, trial_balance=tb or None, capabilities=run["capabilities"],
            load_problems=run["load_problems"], rejected_rows=run["rejected_rows"],
            rejected_total=run["counts"].get("rejected_rows", 0), outside_period=run["counts"].get("outside_period", 0),
            files=run["files"], timezone=meta.get("timezone", "UTC"))

    def accounts(self, run_id: int) -> list[dict]:
        with self.store.connect() as conn:
            rows = conn.execute(
                "SELECT a.akey AS key, a.name, a.code, a.grp AS \"group\", a.cls, a.cls_source, "
                "(SELECT COUNT(*) FROM jt_lines l WHERE l.run_id = a.run_id AND l.account = a.akey) AS lines "
                "FROM jt_accounts a WHERE a.run_id = ? ORDER BY a.code, a.name", (run_id,)).fetchall()
        return [dict(r) for r in rows]

    def set_classes(self, run_id: int, classes: dict[str, str]) -> None:
        with self.store.connect() as conn:
            conn.executemany("UPDATE jt_accounts SET cls = ?, cls_source = 'user' WHERE run_id = ? AND akey = ?",
                             [(c, run_id, k) for k, c in classes.items()])

    def completeness_rows(self, run_id: int) -> list[dict]:
        with self.store.connect() as conn:
            rows = conn.execute(
                "SELECT t.akey AS account, a.name, a.code, a.cls, t.opening, t.movement_dr, t.movement_cr, t.rebuilt, "
                "t.closing AS tb_closing, t.diff, t.ties, t.in_tb FROM jt_tb t LEFT JOIN jt_accounts a "
                "ON a.run_id = t.run_id AND a.akey = t.akey WHERE t.run_id = ? ORDER BY t.ties, t.akey", (run_id,)).fetchall()
        out = []
        for r in rows:
            d = dict(r)
            d["ties"], d["in_tb"] = bool(d["ties"]), bool(d["in_tb"])
            d["name"] = d["name"] or d["account"]
            out.append(d)
        return out

    # ---- results (the latest run of the tests; history is in the activity log)
    def save_results(self, run_id: int, results: Iterable[TestResult]) -> None:
        results = list(results)
        with self.store.connect() as conn:
            conn.execute("DELETE FROM jt_results WHERE run_id = ?", (run_id,))
            conn.execute("DELETE FROM jt_exceptions WHERE run_id = ?", (run_id,))
            conn.executemany(
                "INSERT INTO jt_results (run_id, test_id, status, reason, basis, population_count, population_value, "
                "exception_count, exception_value, params) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                [(run_id, r.id, r.status, r.reason, r.basis, r.population_count, str(r.population_value), r.exception_count,
                  str(r.exception_value), json.dumps(r.params, ensure_ascii=False, default=str)) for r in results])
            rows = [(run_id, e.test_id, e.journal_key, e.subject, json.dumps(e.facts, ensure_ascii=False), str(e.value))
                    for r in results for e in r.exceptions]
            for chunk in _chunks(rows):
                conn.executemany("INSERT INTO jt_exceptions (run_id, test_id, jkey, subject, facts, value) VALUES (?, ?, ?, ?, ?, ?)", chunk)

    def results(self, run_id: int) -> list[dict]:
        with self.store.connect() as conn:
            rows = conn.execute("SELECT * FROM jt_results WHERE run_id = ? ORDER BY test_id", (run_id,)).fetchall()
        return [{**dict(r), "params": json.loads(r["params"])} for r in rows]

    def exceptions(self, run_id: int, test_id: str | None = None, offset: int = 0, limit: int | None = 200) -> tuple[int, list[dict]]:
        where, args = "e.run_id = ?", [run_id]
        if test_id:
            where += " AND e.test_id = ?"
            args.append(test_id)
        with self.store.connect() as conn:
            total = conn.execute(f"SELECT COUNT(*) FROM jt_exceptions e WHERE {where}", args).fetchone()[0]
            sql = (f"SELECT e.id, e.test_id, e.jkey, e.subject, e.facts, e.value, j.number, j.jtype, j.posting_date, "
                   f"j.entry_date, j.document_date, j.entered_by, j.narration FROM jt_exceptions e LEFT JOIN jt_journals j "
                   f"ON j.run_id = e.run_id AND j.jkey = e.jkey WHERE {where} "
                   f"ORDER BY e.test_id, (e.jkey IS NOT NULL), CASE WHEN e.jkey IS NULL THEN e.subject ELSE '' END, "
                   f"j.posting_date, e.jkey, e.id")
            if limit is not None:
                sql += " LIMIT ? OFFSET ?"
                args += [limit, offset]
            rows = conn.execute(sql, args).fetchall()
        out = []
        for r in rows:
            d = dict(r)
            d["facts"] = json.loads(d["facts"])
            out.append(d)
        return total, out

    def flagged_tests(self, run_id: int) -> dict[str, list[str]]:
        """journal key → sorted ids of the tests that flagged it (gap records have no journal and are left out)."""
        with self.store.connect() as conn:
            rows = conn.execute("SELECT jkey, test_id FROM jt_exceptions WHERE run_id = ? AND jkey IS NOT NULL", (run_id,)).fetchall()
        out: dict[str, set] = {}
        for r in rows:
            out.setdefault(r["jkey"], set()).add(r["test_id"])
        return {k: sorted(v) for k, v in out.items()}

    def journal(self, run_id: int, jkey: str) -> dict | None:
        with self.store.connect() as conn:
            r = conn.execute("SELECT * FROM jt_journals WHERE run_id = ? AND jkey = ?", (run_id, jkey)).fetchone()
            if r is None:
                return None
            lines = conn.execute(
                "SELECT l.line_no, l.account, a.name AS account_name, a.cls AS class, l.debit, l.credit, l.description "
                "FROM jt_lines l LEFT JOIN jt_accounts a ON a.run_id = l.run_id AND a.akey = l.account "
                "WHERE l.run_id = ? AND l.jkey = ? ORDER BY l.line_no", (run_id, jkey)).fetchall()
        d = dict(r)
        d["flags"] = json.loads(d["flags"])
        d["lines"] = [dict(x) for x in lines]
        return d

    # ---- explanations
    def put_explanation(self, run_id: int, jkey: str, signature: str, status: str, reason: str, evidence: str, problem: str,
                        model: str | None, prompt_sha256: str | None) -> None:
        with self.store.connect() as conn:
            conn.execute(
                "INSERT OR REPLACE INTO jt_explanations (run_id, jkey, tests_signature, status, reason, evidence, problem, "
                "model, prompt_sha256, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (run_id, jkey, signature, status, reason, evidence, problem, model, prompt_sha256, now_utc()))

    def explanations(self, run_id: int) -> dict[str, dict]:
        with self.store.connect() as conn:
            rows = conn.execute("SELECT * FROM jt_explanations WHERE run_id = ?", (run_id,)).fetchall()
        return {r["jkey"]: dict(r) for r in rows}
