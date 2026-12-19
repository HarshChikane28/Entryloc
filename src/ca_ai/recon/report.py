"""The Excel report for a reconciliation (write-only openpyxl). Every text cell is written as text, so a supplier name or a
narration such as =HYPERLINK(...) can never run as a formula. It is a report only: no entries were made anywhere."""
from __future__ import annotations

import io
import json
from typing import TYPE_CHECKING

from openpyxl import Workbook

from .. import __version__
from ..journals.workpaper import _date_cell, _header, _money_cell, _row, safe_text
from . import RECON_VERSION, uk_vat
from .explain import supplier_note
from .gst_match import BUCKET_MEANING, BUCKETS, HEADS

if TYPE_CHECKING:  # pragma: no cover
    from .runs import Reconciliation

SYNTH = "SYNTHETIC SAMPLE DATA: the companies and suppliers in this report are fictitious"
STATEMENT = ("Report only: no entries were made in the client's books, nothing was sent to any supplier, the GST portal or HMRC. "
             "Matching is done by code; AI text explains differences and never changes a result. "
             "The accountant remains responsible for the conclusions.")
BUCKET_SHEET = {"MATCHED": "Matched", "AMOUNT_DIFFERS": "Amount differs", "IN_BOOKS_NOT_IN_2B": "In books not in 2B",
                "IN_2B_NOT_IN_BOOKS": "In 2B not in books", "PROBABLE_MATCH": "Probable matches",
                "GSTIN_MISMATCH": "GSTIN mismatch", "DUPLICATE_IN_BOOKS": "Duplicates in books", "DUPLICATE_IN_2B": "Duplicates in 2B"}
BANNER_ON = ("Cover", "Summary", "Boxes")


class _Sheets:
    def __init__(self, wb: Workbook, run: dict):
        self.wb, self.run = wb, run

    def new(self, title: str, widths: list[int] | None = None):
        ws = self.wb.create_sheet(title)
        for i, w in enumerate(widths or [], 1):
            ws.column_dimensions[chr(64 + i) if i < 27 else "A"].width = w
        if self.run["is_sample"]:
            ws.append([safe_text(ws, SYNTH, True)])
        ws.append([safe_text(ws, f"{self.run['client_label']} | {self.run['period_label']} | run {self.run['id']}", True)])
        return ws


def _num(d: dict | None, k: str):
    return None if not d else d.get(k)


def _cover(S: _Sheets, run: dict, extra: list[tuple[str, str]]) -> None:
    ws = S.new("Cover", [30, 100])
    rows = [("Client", run["client_label"]), ("Reconciliation", "GSTR-2B against the purchase register" if run["kind"] == "gst_2b"
                                                  else "UK VAT return against the ledger"),
            ("Period", run["period_label"]), ("Entryloc version", __version__), ("Reconciliation version", RECON_VERSION),
            ("Created", f"{run['created_at']} by {run['created_by']}"), ("Input fingerprint (SHA-256)", run["input_fingerprint"] or ""),
            ("Results fingerprint (SHA-256)", run["results_fingerprint"] or ""), ("Tolerance", run["params"].get("tolerance", "")),
            *extra]
    for s in run["sources"]:
        rows.append((f"Source: {s['role']}", f"{s['name']} {('SHA-256 ' + s['sha256']) if s.get('sha256') else '(read live, read-only)'}"))
    for k, v in rows:
        _row(ws, [safe_text(ws, k, True), v])
    ws.append([])
    _row(ws, [safe_text(ws, STATEMENT, True)])
    ws.append([])
    _row(ws, ["Prepared by", "", "Reviewed by", "", "Date", ""])
    for p in run["problems"]:
        _row(ws, ["Note", p])


def _gst(S: _Sheets, rec: "Reconciliation", run: dict, items: list[dict]) -> None:
    s = run["summary"]
    _cover(S, run, [("Client GSTIN (from GSTR-2B)", s.get("client_gstin", "")), ("Return period", s.get("return_period", "")),
                    ("ITC per GSTR-2B", s["itc_per_2b"]), ("ITC per books", s["itc_per_books"]),
                    ("ITC difference (books less 2B)", s["itc_difference"]), ("ITC at risk", s["itc_at_risk"]),
                    ("ITC on probable matches awaiting review", s["itc_pending_review"])])
    ws = S.new("Summary", [26, 8, 14, 14, 14, 14, 14, 14, 14, 14, 14, 14, 16])
    _header(ws, ["Group", "Count", "Taxable (books)", "Taxable (2B)", "IGST (books)", "IGST (2B)", "CGST (books)", "CGST (2B)",
                 "SGST (books)", "SGST (2B)", "Cess (books)", "Cess (2B)", "ITC at risk"])
    for name in BUCKETS:
        b = s["buckets"][name]
        _row(ws, [BUCKET_SHEET[name], b["count"], *(_money_cell(ws, b[f"{side}_{h}"]) for h in ("taxable", "igst", "cgst", "sgst", "cess")
                                                      for side in ("books", "2b")), _money_cell(ws, b["itc_at_risk"])])
    cols = ["Supplier GSTIN (books)", "Supplier GSTIN (2B)", "Supplier name", "Doc type", "Invoice no (books)", "Invoice no (2B)",
            "Date (books)", "Date (2B)", "Voucher no", "Voucher date", *(f"{h.upper() if h != 'taxable' else 'Taxable'} {side}"
                                                                        for h in HEADS for side in ("books", "2B")),
            "Differences", "ITC at risk", "2B ITC availability", "2B ITC reason", "Reverse charge", "Flags", "User decision",
            "AI explanation", "AI status"]
    widths = [18, 18, 26, 8, 18, 18, 12, 12, 12, 12] + [12] * 10 + [30, 12, 12, 12, 10, 30, 14, 60, 10]
    for name in BUCKETS:
        ws = S.new(BUCKET_SHEET[name], widths)
        _row(ws, [safe_text(ws, BUCKET_MEANING[name])])
        _header(ws, cols)
        for it in (i for i in items if i["bucket"] == name):
            b, t = it["books"], it["other"]
            d = b or t
            cells = [_num(b, "supplier_gstin"), _num(t, "supplier_gstin"), d["supplier_name"], d["doc_type"], _num(b, "number"),
                     _num(t, "number"), _date_cell(ws, _num(b, "date")), _date_cell(ws, _num(t, "date")), _num(b, "voucher_no"),
                     _date_cell(ws, _num(b, "voucher_date"))]
            for h in HEADS:
                cells += [_money_cell(ws, _num(b, h)), _money_cell(ws, _num(t, h))]
            cells += [", ".join(f"{k} {v}" for k, v in it["diffs"].items()), _money_cell(ws, it["itc_at_risk"]),
                      _num(t, "itc_available"), _num(t, "itc_reason"), "Yes" if any(x and x.get("reverse_charge") for x in (b, t)) else "",
                      ", ".join(it["flags"]), (it["decision"] or "") + (f": {it['decision_note']}" if it["decision_note"] else ""),
                      it["explanation"], it["ai_status"]]
            _row(ws, cells)
    ws = S.new("Not reconciled in v1", [40, 12])
    _header(ws, ["GSTR-2B section", "Entries"])
    for k, v in (s.get("not_reconciled") or {}).items():
        _row(ws, [k, v])
    if not s.get("not_reconciled"):
        _row(ws, ["None: every section present was reconciled", ""])
    ws = S.new("Supplier notes", [8, 110])
    _row(ws, [safe_text(ws, "Drafts only. Entryloc never sends these.", True)])
    _header(ws, ["Item", "Draft"])
    for it in items:
        note = supplier_note(run, it)
        if note:
            _row(ws, [it["item_no"], note])


def _vat(S: _Sheets, rec: "Reconciliation", run: dict, items: list[dict]) -> None:
    s = run["summary"]
    _cover(S, run, [("Scheme covered", uk_vat.SCHEME_NOTE), ("VAT accounts used", ", ".join(s.get("vat_account_names", []))),
                    ("Boxes that differ", ", ".join(map(str, s.get("differing_boxes", []))) or "none"),
                    ("Return arithmetic", "ok" if s.get("arithmetic_ok") else "FAILS: see Arithmetic checks")])
    ws = S.new("Boxes", [6, 52, 16, 16, 14, 16, 90])
    _header(ws, ["Box", "Description", "Return value", "Ledger value", "Difference", "Status", "How the ledger value is computed"])
    for it in (i for i in items if i["bucket"] == "BOX"):
        r = it["books"]
        _row(ws, [r["box"], r["description"], _money_cell(ws, r["return"]), _money_cell(ws, r["ledger"]),
                  _money_cell(ws, r["difference"]), r["status"], r["how"]])
    ws = S.new("Arithmetic checks", [48, 8, 80])
    _header(ws, ["Check", "OK", "Message"])
    for c in s.get("arithmetic", []):
        _row(ws, [c["check"], "yes" if c["ok"] else "NO", c["message"]])
    ws = S.new("VAT account lines", [14, 12, 12, 40, 28, 14, 14, 14, 60])
    _header(ws, ["Journal", "Date", "Kind", "Narration", "Account", "Debit", "Credit", "Journal value", ""])
    for l in s.get("vat_lines", []):
        _row(ws, [l["number"], _date_cell(ws, l["date"]), l["kind"], l["narration"], l["account"], _money_cell(ws, l["debit"]),
                  _money_cell(ws, l["credit"]), _money_cell(ws, l["value"])])
    for bucket, title in (("SETTLEMENT", "Settlements excluded"), ("UNCLASSIFIED", "Unclassified"), ("NO_VAT", "No VAT journals")):
        ws = S.new(title, [14, 12, 40, 14, 14, 60])
        _header(ws, ["Journal", "Date", "Narration", "Value", "Explanation", "Why listed"])
        for it in (i for i in items if i["bucket"] == bucket):
            j = it["books"]
            _row(ws, [j["number"], _date_cell(ws, j["date"]), j["narration"], _money_cell(ws, j["value"]), it["explanation"], j.get("reason", "")])
    ws = S.new("AI explanations", [8, 100, 12])
    _header(ws, ["Box / item", "Explanation", "Status"])
    for it in items:
        if it["explanation"] or it["ai_status"] == "withheld":
            _row(ws, [f"box {it['books']['box']}" if it["bucket"] == "BOX" else it["books"]["number"], it["explanation"], it["ai_status"]])


def build_report(rec: "Reconciliation", run_id: int) -> bytes:
    run = rec._run(run_id)
    items = rec.repo.items(run_id)[1]
    wb = Workbook(write_only=True)
    S = _Sheets(wb, run)
    (_gst if run["kind"] == "gst_2b" else _vat)(S, rec, run, items)
    ws = S.new("Parameters", [30, 100])
    _row(ws, ["Parameters", json.dumps(run["params"], ensure_ascii=False, default=str)])
    ws = S.new("Activity log", [8, 26, 22, 28, 100, 66])
    _header(ws, ["Seq", "Time (UTC)", "Actor", "Action", "Details", "Hash"])
    ok, problems = rec.svc.audit.verify()
    for en in rec.svc.audit.entries():
        if str(en.get("action", "")).startswith("recon_") and en.get("details", {}).get("run_id") == run_id:
            _row(ws, [en["seq"], en["ts"], en["actor"], en["action"],
                      json.dumps(en["details"], ensure_ascii=False, separators=(",", ":"), default=str), en["hash"]])
    _row(ws, [None, None, None, safe_text(ws, "Chain check", True), "verified" if ok else "BROKEN: " + "; ".join(problems[:3])])
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()
