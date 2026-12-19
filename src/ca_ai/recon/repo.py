"""Database access for reconciliation runs (recon_runs, recon_items). Money inside the JSON is text, so it stays exact."""
from __future__ import annotations

import json

from ..store import NotFound, Store, now_utc

JSON_RUN = ("params", "sources", "progress", "summary", "problems", "explain_progress")
RUN_COLUMNS = {"company_id", "client_label", "kind", "period_label", "period_start", "period_end", "params", "sources", "status",
               "progress", "summary", "problems", "input_fingerprint", "results_fingerprint", "engine_version", "recon_version",
               "explain_status", "explain_progress", "is_sample", "created_by", "created_at", "error"}
JSON_ITEM = ("books", "other", "diffs", "flags")
ITEM_UPDATE = {"decision", "decided_by", "decided_at", "decision_note", "explanation", "note_paragraph", "ai_status", "ai_problem"}


def _dump(v) -> str:
    return json.dumps(v, ensure_ascii=False, default=str)


class ReconRepo:
    def __init__(self, store: Store):
        self.store = store

    def create_run(self, **fields) -> int:
        unknown = set(fields) - RUN_COLUMNS
        if unknown:
            raise ValueError(f"unknown run fields {sorted(unknown)}")
        fields.setdefault("created_at", now_utc())
        vals = [_dump(v) if k in JSON_RUN else v for k, v in fields.items()]
        with self.store.connect() as conn:
            return conn.execute(f"INSERT INTO recon_runs ({', '.join(fields)}) VALUES ({', '.join('?' for _ in fields)})",
                                vals).lastrowid

    @staticmethod
    def _run(row) -> dict:
        d = dict(row)
        for c in JSON_RUN:
            d[c] = json.loads(d[c]) if d.get(c) else ([] if c in ("sources", "problems") else {})
        d["is_sample"] = bool(d["is_sample"])
        return d

    def get_run(self, run_id: int) -> dict:
        try:
            with self.store.connect() as conn:
                row = conn.execute("SELECT * FROM recon_runs WHERE id = ?", (run_id,)).fetchone()
        except OverflowError:
            row = None
        if row is None:
            raise NotFound(f"reconciliation {run_id}")
        return self._run(row)

    def list_runs(self, company_id: int | None = None, kind: str | None = None) -> list[dict]:
        sql, args = "SELECT * FROM recon_runs WHERE 1=1", []
        if company_id is not None:
            sql += " AND (company_id = ? OR is_sample = 1)"
            args.append(company_id)
        if kind:
            sql += " AND kind = ?"
            args.append(kind)
        try:
            with self.store.connect() as conn:
                return [self._run(r) for r in conn.execute(sql + " ORDER BY id DESC", args).fetchall()]
        except OverflowError:
            return []

    def update_run(self, run_id: int, **fields) -> None:
        unknown = set(fields) - RUN_COLUMNS
        if unknown:
            raise ValueError(f"unknown run fields {sorted(unknown)}")
        vals = [_dump(v) if k in JSON_RUN else v for k, v in fields.items()]
        with self.store.connect() as conn:
            conn.execute(f"UPDATE recon_runs SET {', '.join(f'{k} = ?' for k in fields)} WHERE id = ?", [*vals, run_id])

    def stale_loading(self) -> list[int]:
        with self.store.connect() as conn:
            return [r[0] for r in conn.execute("SELECT id FROM recon_runs WHERE status = 'loading'").fetchall()]

    def stale_explaining(self) -> list[int]:
        with self.store.connect() as conn:
            return [r[0] for r in conn.execute("SELECT id FROM recon_runs WHERE explain_status = 'running'").fetchall()]

    # ---- items
    def replace_items(self, run_id: int, items: list[dict]) -> None:
        """Written once per matching. Earlier decisions are not carried over: a different VAT account choice or a new
        matching is a new result."""
        with self.store.connect() as conn:
            conn.execute("DELETE FROM recon_items WHERE run_id = ?", (run_id,))
            conn.executemany(
                "INSERT INTO recon_items (run_id, item_no, bucket, books, other, diffs, flags, itc_at_risk, reason) "
                "VALUES (?,?,?,?,?,?,?,?,?)",
                [(run_id, n, it["bucket"], _dump(it.get("books")) if it.get("books") is not None else None,
                  _dump(it.get("other")) if it.get("other") is not None else None, _dump(it.get("diffs") or {}),
                  _dump(it.get("flags") or []), it.get("itc_at_risk", "0.00"), it.get("reason", ""))
                 for n, it in enumerate(items, 1)])

    @staticmethod
    def _item(row) -> dict:
        d = dict(row)
        for c in JSON_ITEM:
            d[c] = json.loads(d[c]) if d.get(c) else ({} if c == "diffs" else ([] if c == "flags" else None))
        return d

    def items(self, run_id: int, bucket: str | None = None, offset: int = 0, limit: int | None = None) -> tuple[int, list[dict]]:
        sql, args = " FROM recon_items WHERE run_id = ?", [run_id]
        if bucket:
            sql += " AND bucket = ?"
            args.append(bucket)
        with self.store.connect() as conn:
            total = conn.execute("SELECT COUNT(*)" + sql, args).fetchone()[0]
            q = "SELECT *" + sql + " ORDER BY item_no" + ("" if limit is None else " LIMIT ? OFFSET ?")
            rows = conn.execute(q, args if limit is None else [*args, limit, offset]).fetchall()
        return total, [self._item(r) for r in rows]

    def item(self, run_id: int, n: int) -> dict | None:
        try:
            with self.store.connect() as conn:
                row = conn.execute("SELECT * FROM recon_items WHERE run_id = ? AND item_no = ?", (run_id, n)).fetchone()
        except OverflowError:
            return None
        return None if row is None else self._item(row)

    def update_item(self, run_id: int, n: int, **fields) -> None:
        unknown = set(fields) - ITEM_UPDATE
        if unknown:
            raise ValueError(f"unknown item fields {sorted(unknown)}")
        with self.store.connect() as conn:
            conn.execute(f"UPDATE recon_items SET {', '.join(f'{k} = ?' for k in fields)} WHERE run_id = ? AND item_no = ?",
                         [*fields.values(), run_id, n])

    def bucket_counts(self, run_id: int) -> dict[str, int]:
        with self.store.connect() as conn:
            return dict(conn.execute("SELECT bucket, COUNT(*) FROM recon_items WHERE run_id = ? GROUP BY bucket", (run_id,)).fetchall())
