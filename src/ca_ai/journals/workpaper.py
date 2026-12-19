"""The Excel working paper for a run (write-only openpyxl, so a large run doesn't fill memory).

Every text cell is written as text: a client's narration like =HYPERLINK(...) or -1+1 can never run as a formula."""
from __future__ import annotations

import io
import json
from datetime import date, datetime
from decimal import Decimal
from typing import TYPE_CHECKING

from openpyxl import Workbook
from openpyxl.cell import WriteOnlyCell
from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE, Cell
from openpyxl.styles import Font

from .. import __version__
from . import rules
from .model import population

if TYPE_CHECKING:  # pragma: no cover
    from .runs import JournalTesting

MONEY = "#,##0.00"
DATEF = "yyyy-mm-dd"
MAX_POPULATION_LINES = 1_000_000
MAX_CELL = 32_000
MAX_LINES_TEXT = 12
SYNTH = "SYNTHETIC SAMPLE DATA: Northgate Trading Ltd is fictitious"
STATEMENT = ("Tests are run by deterministic code. AI text explains exceptions and never changes a result. "
             "The audit firm remains responsible for the procedures and conclusions.")
BOLD = Font(bold=True)


def safe_text(ws, value, bold: bool = False) -> WriteOnlyCell:
    text = "" if value is None else str(value)
    text = ILLEGAL_CHARACTERS_RE.sub("", text)[:MAX_CELL]
    cell = WriteOnlyCell(ws, value=text)
    cell.data_type = "s"  # never a formula, whatever it starts with
    if bold:
        cell.font = BOLD
    return cell


def _money_cell(ws, value):
    if value is None or value == "":
        return None
    d = Decimal(str(value))
    if len(d.as_tuple().digits) > 15:
        return safe_text(ws, f"{d:.2f}")
    cell = WriteOnlyCell(ws, value=d)
    cell.number_format = MONEY
    return cell


def _date_cell(ws, value):
    if not value:
        return None
    d = value if isinstance(value, date) else date.fromisoformat(str(value)[:10])
    cell = WriteOnlyCell(ws, value=d)
    cell.number_format = DATEF
    return cell


def _facts_text(facts: dict) -> str:
    return "; ".join(f"{k}: {json.dumps(v, ensure_ascii=False, default=str) if isinstance(v, (list, dict)) else v}"
                     for k, v in facts.items())


def _account_label(accounts: dict, key: str) -> str:
    a = accounts.get(key)
    if a is None:
        return key
    return f"{a.code} {a.name}".strip() if a.code and a.code != a.name else (a.name or key)


def _lines_text(journal, accounts: dict | None = None) -> str:
    accounts = accounts or {}
    return "; ".join(f"{'Dr' if ln.debit else 'Cr'} {_account_label(accounts, ln.account)} {ln.debit or ln.credit:,.2f}"
                     for ln in journal.lines[:MAX_LINES_TEXT]) + \
        (f"; and {len(journal.lines) - MAX_LINES_TEXT} more lines" if len(journal.lines) > MAX_LINES_TEXT else "")


class _Sheets:
    def __init__(self, wb: Workbook, run: dict):
        self.wb, self.run = wb, run

    def new(self, title: str, widths: list[int] | None = None):
        ws = self.wb.create_sheet(title)
        for i, w in enumerate(widths or [], 1):
            ws.column_dimensions[chr(64 + i) if i < 27 else "A"].width = w
        if self.run["is_sample"]:
            ws.append([safe_text(ws, SYNTH, True)])
        ws.append([safe_text(ws, f"{self.run['client_label']} | {self.run['period_start']} to {self.run['period_end']} | "
                                 f"run {self.run['id']}", True)])
        if self.run["override_reason"] and (title == "Cover" or (title.startswith("JT") and len(title) == 4)):
            ws.append([safe_text(ws, "POPULATION NOT SHOWN COMPLETE: tests run on the auditor's override: "
                                     f"{self.run['override_reason']} ({self.run['override_by']}, {self.run['override_at']})", True)])
        if self.run.get("_stale") and (title in ("Cover", "Summary") or (title.startswith("JT") and len(title) == 4)):
            ws.append([safe_text(ws, "RESULTS ARE STALE: parameters or account classes were changed after the tests ran. "
                                     "Run the tests again before relying on this sheet.", True)])
        return ws


def _row(ws, cells: list) -> None:
    out = []
    for c in cells:
        if isinstance(c, Cell) or c is None:
            out.append(c)
        elif isinstance(c, (int, float)) and not isinstance(c, bool):
            out.append(c)
        else:
            out.append(safe_text(ws, c))
    ws.append(out)


def _header(ws, names: list[str]) -> None:
    ws.append([safe_text(ws, n, True) for n in names])


def build_workpaper(jt: "JournalTesting", run_id: int) -> bytes:
    repo, svc = jt.repo, jt.svc
    run = repo.get_run(run_id)
    view = jt.view(run_id)
    ds = repo.load_dataset(run_id)
    by_key = ds.by_key()
    results = {r["test_id"]: r for r in repo.results(run_id)}
    expl = repo.explanations(run_id)
    flagged = repo.flagged_tests(run_id)
    wb = Workbook(write_only=True)
    S = _Sheets(wb, {**run, "_stale": bool(view["results_stale"])})
    log_all = [e for e in svc.audit.entries() if str(e.get("action", "")).startswith("jt_")
               and (e.get("details") or {}).get("run_id") == run_id]
    ok, problems = svc.audit.verify()
    entries = svc.audit.entries()
    last_hash = entries[-1]["hash"] if entries else ""

    # ---- Cover
    ws = S.new("Cover", [34, 90])
    ws.append([safe_text(ws, "Journal entry testing: working paper", True)])
    model = svc.model_choice or {}
    e = view["explain"]
    cover = [
        ("Client", run["client_label"]), ("Source", run["source"]), ("Source detail", run["source_label"]),
        ("Period", f"{run['period_start']} to {run['period_end']}"), ("Jurisdiction", run["jurisdiction"]),
        ("Currency", ds.currency), ("Run id", run_id), ("Created by", run["created_by"]), ("Created at (UTC)", run["created_at"]),
        ("Tested by", run["tested_by"] or ""), ("Tested at (UTC)", run["tested_at"] or ""),
        ("Entryloc version", __version__), ("Rules version", run["rules_version"]),
        ("Input fingerprint (SHA-256)", run["input_fingerprint"] or ""), ("Results fingerprint", run["results_fingerprint"] or ""),
        ("Files", "; ".join(f"{f['name']} (SHA-256 {f['sha256']})" for f in run["files"]) or "none (read from the books)"),
        ("Completeness", run["completeness_status"]), ("Completeness reasons", "; ".join(run["completeness"].get("reasons", []))),
    ]
    if view["results_stale"]:
        cover += [("RESULTS ARE STALE", "Parameters or account classes were changed after the tests ran. The results in this "
                                        "paper are from the earlier settings; run the tests again.")]
    if run["override_reason"]:
        cover += [("Completeness override", f"{run['override_reason']} (by {run['override_by']} at {run['override_at']})")]
    cover += [
        ("Model", f"{model.get('provider', '')} {model.get('model', '')}".strip()),
        ("AI explanations", f"{e['done']} done, {e['withheld']} withheld, {e['pending']} pending, {e['stale']} stale"),
        ("Activity log chain", "verified" if ok else "BROKEN: " + "; ".join(problems[:3])), ("Last activity-log entry hash", last_hash),
        ("Statement", STATEMENT), ("Prepared by", ""), ("Date prepared", ""), ("Reviewed by", ""), ("Date reviewed", ""),
    ]
    for k, v in cover:
        _row(ws, [safe_text(ws, k, True), v if not isinstance(v, int) else v])

    # ---- Summary
    ws = S.new("Summary", [8, 30, 16, 50, 50, 12, 16, 12, 16, 60])
    _header(ws, ["ID", "Test", "Status", "Reason", "Basis", "Population (journals)", "Population value", "Exceptions",
                 "Exception value", "Parameters"])
    for t in rules.TESTS:
        r = results.get(t.id)
        if r is None:
            _row(ws, [t.id, t.name, "not run"])
            continue
        _row(ws, [t.id, t.name, r["status"], r["reason"], r["basis"], r["population_count"],
                  _money_cell(ws, r["population_value"]), r["exception_count"], _money_cell(ws, r["exception_value"]),
                  json.dumps(r["params"], ensure_ascii=False, default=str)])

    # ---- Completeness
    ws = S.new("Completeness", [14, 34, 14, 16, 16, 16, 18, 18, 16, 8])
    c = run["completeness"]
    for label, val in [("Status", run["completeness_status"]), ("Reasons", "; ".join(c.get("reasons", [])) or "none"),
                       ("Unbalanced journals", c.get("journals_unbalanced", 0)), ("Rejected rows", c.get("rejected_rows", 0)),
                       ("Journals outside the period", c.get("outside_period", 0)),
                       ("Cancelled / optional vouchers excluded", c.get("excluded_flagged", 0)),
                       ("Accounts not in the trial balance", c.get("accounts_not_in_tb", 0)),
                       ("Total debits", c.get("debit_total")), ("Total credits", c.get("credit_total"))]:
        _row(ws, [safe_text(ws, label, True), val if not isinstance(val, int) else val])
    ws.append([])
    _header(ws, ["Code", "Account", "Class", "Opening (client TB)", "Movement Dr", "Movement Cr", "Rebuilt closing",
                 "Client TB closing", "Difference", "Ties"])
    t_dr = t_cr = t_diff = Decimal("0")
    for r in repo.completeness_rows(run_id):
        _row(ws, [r["code"] or r["account"], r["name"], r["cls"], _money_cell(ws, r["opening"]), _money_cell(ws, r["movement_dr"]),
                  _money_cell(ws, r["movement_cr"]), _money_cell(ws, r["rebuilt"]), _money_cell(ws, r["tb_closing"]),
                  _money_cell(ws, r["diff"]), "yes" if r["ties"] else "NO"])
        t_dr += Decimal(r["movement_dr"])
        t_cr += Decimal(r["movement_cr"])
        t_diff += Decimal(r["diff"])
    _row(ws, [safe_text(ws, "Totals", True), None, None, None, _money_cell(ws, t_dr), _money_cell(ws, t_cr), None, None,
              _money_cell(ws, t_diff)])

    # ---- Parameters
    ws = S.new("Parameters", [28, 60, 30, 28, 24])
    _header(ws, ["Name", "Value used", "Default", "Changed by", "Changed at (UTC)"])
    defaults = rules.default_params(run["jurisdiction"], date.fromisoformat(run["period_start"]), date.fromisoformat(run["period_end"]))
    changed: dict[str, tuple[str, str]] = {}
    for en in log_all:
        if en["action"] == "jt_params_changed":
            for k in (en["details"].get("after") or {}):
                changed[k] = (en["actor"], en["ts"])
    used = view["tested_params"] if view["results_stale"] and view["tested_params"] else view["params"]
    if view["results_stale"]:
        _row(ws, [safe_text(ws, "STALE: parameters or account classes changed after the tests ran; the values below are the ones "
                                "the results on the other sheets used. Run the tests again for a current paper.", True)])
    for name, value in used.items():
        who, when = changed.get(name, ("", ""))
        _row(ws, [name, json.dumps(value, ensure_ascii=False, default=str), json.dumps(defaults.get(name), ensure_ascii=False, default=str),
                  who, when])
    _row(ws, [safe_text(ws, "Timezone", True), ds.timezone])
    _row(ws, [safe_text(ws, "Capabilities", True), json.dumps(run["capabilities"])])

    # ---- Definitions
    ws = S.new("Definitions", [8, 30, 70, 50, 60, 30])
    _header(ws, ["ID", "Name", "Definition", "Population rule", "Parameters", "Data needed"])
    for t in rules.TESTS:
        _row(ws, [t.id, t.name, t.definition, t.population, ", ".join(p.name for p in t.params), ", ".join(t.needs)])

    # ---- per-test sheets and all exceptions
    cols = ["Journal no", "Type", "Posting date", "Entry date", "Document date", "Entered by", "Narration", "Value", "Lines",
            "Why flagged", "AI reason", "AI evidence to check", "AI status", "Auditor note", "Cleared?"]
    widths = [14, 12, 12, 12, 12, 14, 40, 14, 60, 60, 50, 40, 12, 30, 10]
    sheets: dict[str, tuple] = {}
    all_rows = []
    for t in rules.TESTS:
        ws = S.new(t.id, widths)
        r = results.get(t.id)
        _row(ws, [safe_text(ws, f"{t.id} {t.name}", True), t.definition])
        _row(ws, ["Status", r["status"] if r else "not run", r["reason"] if r else ""])
        if r:
            _row(ws, ["Population", r["population_count"], _money_cell(ws, r["population_value"]), "Exceptions",
                      r["exception_count"], _money_cell(ws, r["exception_value"])])
            _row(ws, ["Parameters", json.dumps(r["params"], ensure_ascii=False, default=str)])
        ws.append([])
        _header(ws, cols)
        sheets[t.id] = ws
    _, exc_rows = repo.exceptions(run_id, None, 0, None)
    for x in exc_rows:
        j = by_key.get(x["jkey"]) if x["jkey"] else None
        ex = expl.get(x["jkey"]) if x["jkey"] else None
        sig = ",".join(flagged.get(x["jkey"], [])) if x["jkey"] else ""
        if x["jkey"] is None:
            status, reason, evidence = "code", jt._gap_text(x["facts"]), ""
        elif ex is None or ex["tests_signature"] != sig:
            status, reason, evidence = ("stale" if ex else "pending"), "", ""
        else:
            status = ex["status"]
            reason, evidence = (ex["reason"], ex["evidence"]) if status == "done" else ("", "")
        cells = [x["number"] if j else x["subject"], x["jtype"], _date_cell(ws, x["posting_date"]), _date_cell(ws, x["entry_date"]),
                 _date_cell(ws, x["document_date"]), x["entered_by"], x["narration"], _money_cell(ws, x["value"]),
                 _lines_text(j, ds.accounts) if j else "", _facts_text(x["facts"]), reason, evidence, status, "", ""]
        _row(sheets[x["test_id"]], cells)
        all_rows.append([x["test_id"], *cells])
    ws = S.new("All exceptions", [8, *widths])
    _header(ws, ["Test", *cols])
    for cells in all_rows:
        _row(ws, cells)

    # ---- Population
    ws = S.new("Population", [22, 12, 10, 12, 12, 12, 14, 14, 30, 14, 14, 40, 20])
    pop = population(ds.journals)
    n_lines = sum(len(j.lines) for j in pop)
    if n_lines > MAX_POPULATION_LINES:
        _row(ws, [f"Too many lines for one sheet ({n_lines}); the population is in Entryloc's database for run {run_id}"])
    else:
        _header(ws, ["Journal key", "Number", "Type", "Posting date", "Entry date", "Document date", "Entered by", "Account code",
                     "Account", "Debit", "Credit", "Description", "Flags"])
        for j in pop:
            for ln in j.lines:
                a = ds.accounts.get(ln.account)
                _row(ws, [j.key, j.number, j.jtype, _date_cell(ws, j.posting_date), _date_cell(ws, j.entry_date),
                          _date_cell(ws, j.document_date), j.entered_by, a.code if a else "", a.name if a else ln.account,
                          _money_cell(ws, ln.debit), _money_cell(ws, ln.credit), ln.description, ", ".join(sorted(j.flags))])

    # ---- Accounts
    ws = S.new("Accounts", [14, 14, 36, 24, 14, 12])
    _header(ws, ["Key", "Code", "Name", "Group", "Class", "Class source"])
    for a in repo.accounts(run_id):
        _row(ws, [a["key"], a["code"], a["name"], a["group"], a["cls"], a["cls_source"]])

    # ---- Activity log
    ws = S.new("Activity log", [8, 26, 22, 28, 100, 66])
    _header(ws, ["Seq", "Time (UTC)", "Actor", "Action", "Details", "Hash"])
    for en in log_all:
        _row(ws, [en["seq"], en["ts"], en["actor"], en["action"],
                  json.dumps(en["details"], ensure_ascii=False, separators=(",", ":"), default=str), en["hash"]])
    _row(ws, [None, None, None, safe_text(ws, "Chain check", True), "verified" if ok else "BROKEN: " + "; ".join(problems[:3])])

    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()
