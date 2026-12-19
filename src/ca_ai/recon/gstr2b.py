"""Read a GSTR-2B download: the portal's JSON (fully supported) or its Excel (beta: header detection only).

The JSON layout follows the portal's `docdata.b2b[]` / `docdata.cdnr[]` sections. PROBE: the field names have not been
checked against a real download; the reader tolerates missing optional keys and says what it didn't recognise.
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from pathlib import Path

from ..money import parse_amount_checked
from .gst_match import ZERO, GstDoc


class Gstr2bError(ValueError):
    """The file is not a GSTR-2B this reader can use; the message is for the user."""


NOT_2B = "This isn't a GSTR-2B JSON file"
RECONCILED_SECTIONS = {"b2b", "cdnr"}
SECTION_NAMES = {"b2ba": "B2BA (amended invoices)", "cdnra": "CDNRA (amended notes)", "isd": "ISD (input service distributor)",
                 "impg": "IMPG (import of goods)", "impgsez": "IMPGSEZ (imports from SEZ)"}


@dataclass
class Gstr2bRead:
    docs: list[GstDoc]
    client_gstin: str
    period: str                       # "MMYYYY"
    not_reconciled: dict[str, int] = field(default_factory=dict)
    problems: list[str] = field(default_factory=list)
    beta: bool = False

    @property
    def period_end(self) -> date | None:
        try:
            if len(self.period) != 6 or not self.period.isascii() or not self.period.isdigit():
                return None
            m, y = int(self.period[:2]), int(self.period[2:])
            if not 1 <= m <= 12:
                return None
            nxt = date(y + (m == 12), m % 12 + 1, 1)
            return date.fromordinal(nxt.toordinal() - 1)
        except (ValueError, IndexError):
            return None

    @property
    def period_label(self) -> str:
        return f"{self.period[:2]}/{self.period[2:]}" if len(self.period) == 6 else self.period


def _d(x) -> Decimal:
    if x is None or x == "":
        return ZERO
    if isinstance(x, Decimal):
        return x.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    return parse_amount_checked(x)[0]


def _date(text) -> date | None:
    text = str(text or "").strip()
    for fmt in ("%d-%m-%Y", "%d/%m/%Y", "%Y-%m-%d"):
        try:
            return datetime.strptime(text, fmt).date()
        except ValueError:
            pass
    return None


def _sum_items(doc: dict) -> dict[str, Decimal]:
    items = doc.get("items")
    if items is not None and not isinstance(items, list):
        raise TypeError("items must be a list")
    src = items if isinstance(items, list) and items else [doc]
    out = dict(taxable=ZERO, igst=ZERO, cgst=ZERO, sgst=ZERO, cess=ZERO)
    for it in src:
        if not isinstance(it, dict):
            continue
        out["taxable"] += _d(it.get("txval"))
        for h in ("igst", "cgst", "sgst", "cess"):
            out[h] += _d(it.get(h))
    return out


AMOUNT_KEYS = ("txval", "igst", "cgst", "sgst", "cess")
MAX_EXCEL_ROWS = 1_000_000


def _has_amounts(doc: dict) -> bool:
    items = doc.get("items")
    src = items if isinstance(items, list) and items else [doc]
    return any(isinstance(it, dict) and any(k in it for k in AMOUNT_KEYS) for it in src)


def _note(problems: list[str], found: list[str], text: str) -> None:
    if found:
        more = f" and {len(found) - 3} more" if len(found) > 3 else ""
        problems.append(f"{len(found)} {text} ({', '.join(found[:3])}{more}).")


def read_json(data: bytes) -> Gstr2bRead:
    try:
        root = json.loads(data.decode("utf-8-sig"), parse_float=Decimal, parse_int=Decimal)
    except RecursionError:
        raise Gstr2bError(f"{NOT_2B}: its JSON is nested far too deeply to be a portal download.") from None
    except (ValueError, UnicodeDecodeError):
        raise Gstr2bError(f"{NOT_2B}: it can't be read as JSON.") from None
    inner = root.get("data") if isinstance(root, dict) and isinstance(root.get("data"), dict) else root
    if not isinstance(inner, dict) or not isinstance(inner.get("docdata"), dict):
        raise Gstr2bError(f"{NOT_2B}: it has no docdata section. Download GSTR-2B (not GSTR-1 or 3B) from the GST portal as JSON.")
    docdata = inner["docdata"]
    client = "".join(str(inner.get("gstin") or "").split()).upper()
    period = str(inner.get("rtnprd") or "").strip()
    out = Gstr2bRead([], client, period)
    negative: list[str] = []
    no_ctin: list[str] = []
    bad_date: list[str] = []
    no_amounts: list[str] = []
    bad_kind: list[str] = []

    def watch(where: str, ctin, raw_date, t: dict, doc: dict) -> None:
        if not str(ctin or "").strip():
            no_ctin.append(where)
        if _date(raw_date) is None:
            bad_date.append(where)
        if any(v < 0 for v in t.values()):
            negative.append(where)
        if not _has_amounts(doc):
            no_amounts.append(where)

    try:
        for si, sup in enumerate(docdata.get("b2b") or []):
            for ii, inv in enumerate(sup.get("inv") or []):
                t = _sum_items(inv)
                where = f"b2b[{si}].inv[{ii}]"
                watch(where, sup.get("ctin"), inv.get("dt"), t, inv)
                out.docs.append(GstDoc(
                    "2b", where, sup.get("ctin", ""), str(sup.get("trdnm") or ""), "INV", str(inv.get("inum") or ""),
                    _date(inv.get("dt")), **t, value=_d(inv.get("val")), pos=str(inv.get("pos") or ""),
                    reverse_charge=str(inv.get("rev") or "N").upper() == "Y", itc_available=str(inv.get("itcavl") or "") or None,
                    itc_reason=str(inv.get("rsn") or ""), period=str(sup.get("supprd") or "")))
        for si, sup in enumerate(docdata.get("cdnr") or []):
            for ii, nt in enumerate(sup.get("nt") or []):
                t = _sum_items(nt)
                where = f"cdnr[{si}].nt[{ii}]"
                # the portal's note type is `ntty`; `typ` is read only when it is C or D (never guessed from anything else)
                raw = nt.get("ntty") if nt.get("ntty") not in (None, "") else nt.get("typ")
                code = str(raw or "").strip().upper()
                if code not in ("C", "D"):
                    bad_kind.append(where)
                    continue
                kind = "CRN" if code == "C" else "DBN"
                watch(where, sup.get("ctin"), nt.get("dt"), t, nt)
                out.docs.append(GstDoc(
                    "2b", where, sup.get("ctin", ""), str(sup.get("trdnm") or ""), kind, str(nt.get("ntnum") or ""),
                    _date(nt.get("dt")), **t, value=_d(nt.get("val")), pos=str(nt.get("pos") or ""),
                    reverse_charge=str(nt.get("rev") or "N").upper() == "Y", itc_available=str(nt.get("itcavl") or "") or None,
                    itc_reason=str(nt.get("rsn") or ""), period=str(sup.get("supprd") or "")))
    except (AttributeError, TypeError, ValueError, InvalidOperation):
        raise Gstr2bError(f"{NOT_2B}: the invoice sections aren't in the shape the portal uses.") from None
    _note(out.problems, bad_kind, "notes have an unreadable note type (not C or D) and were left out of the match")
    _note(out.problems, negative, "documents have a negative amount (taken as given, not as a credit)")
    _note(out.problems, no_ctin, "documents have no supplier GSTIN (ctin)")
    _note(out.problems, bad_date, "documents have a missing or unreadable date")
    _note(out.problems, no_amounts, "documents have none of the expected amount fields (txval, igst, cgst, sgst, cess); "
                                    "their amounts were read as zero. Is this a GSTR-2A-shaped file?")
    for key, value in docdata.items():
        if key not in RECONCILED_SECTIONS:
            n = len(value) if isinstance(value, (list, dict)) else 0
            if n:
                out.not_reconciled[SECTION_NAMES.get(key, key)] = n
    if not out.docs and not out.not_reconciled and "b2b" not in docdata and "cdnr" not in docdata:
        raise Gstr2bError(f"{NOT_2B}: it has neither b2b nor cdnr sections.")
    if not out.docs:
        out.problems.append("This GSTR-2B has no invoices or notes in its B2B or CDNR sections (empty file?). Every book invoice would "
                            "show as not in 2B: check you downloaded the right month.")
    return out


# ---- the Excel download (beta) ------------------------------------------------------------------------------------
_H = {
    "supplier_gstin": ["gstin of supplier"], "supplier_name": ["trade/legal name", "trade legal name", "supplier name"],
    "number": ["invoice number", "note number", "invoice no", "note no"], "doc_kind": ["note type", "invoice type"],
    "date": ["invoice date", "note date"], "value": ["invoice value", "note value"], "pos": ["place of supply"],
    "reverse_charge": ["supply attract reverse charge", "reverse charge"], "taxable": ["taxable value"],
    "igst": ["integrated tax"], "cgst": ["central tax"], "sgst": ["state/ut tax", "state ut tax"], "cess": ["cess"],
    "itc": ["itc availability"], "reason": ["reason"], "period": ["gstr-1/iff/gstr-5 period", "return period"],
}


def _norm(h) -> str:
    return " ".join(str(h or "").replace("(₹)", "").replace("₹", "").replace("\n", " ").lower().split())


def read_excel(data: bytes, filename: str) -> Gstr2bRead:
    import io
    import openpyxl
    try:
        wb = openpyxl.load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    except Exception:
        raise Gstr2bError("This isn't a GSTR-2B Excel file: it can't be opened as a workbook.") from None
    out = Gstr2bRead([], "", "", beta=True)
    out.problems.append("GSTR-2B Excel is read in beta (header detection only): check the totals against the portal, or use the JSON.")
    seen = False
    for ws in wb.worksheets:
        title = ws.title.strip().lower()
        if title not in ("b2b", "b2b-cdnr", "b2b - cdnr", "cdnr"):
            continue
        rows = [list(r) for r in ws.iter_rows(max_row=MAX_EXCEL_ROWS + 1, values_only=True)]
        if len(rows) > MAX_EXCEL_ROWS:
            raise Gstr2bError(f"The GSTR-2B Excel sheet {ws.title!r} has more than {MAX_EXCEL_ROWS:,} rows; use the portal's JSON.")
        hdr = _find_header(rows)
        if hdr is None:
            raise Gstr2bError(f"This isn't a GSTR-2B Excel file: no header row with 'GSTIN of supplier' and an invoice or note "
                              f"number was found on sheet {ws.title!r}.")
        names, start = hdr
        cols = {}
        for role, syns in _H.items():
            for i, n in enumerate(names):
                if n in syns and role not in cols:
                    cols[role] = i
        missing = [r for r in ("supplier_gstin", "number", "date", "taxable") if r not in cols]
        if missing:
            raise Gstr2bError(f"The GSTR-2B Excel sheet {ws.title!r} has no column for {', '.join(missing)}.")
        credit = "cdnr" in title
        seen = True
        for n, r in enumerate(rows[start:], start + 1):
            g = lambda role: (r[cols[role]] if role in cols and cols[role] < len(r) else None)  # noqa: E731
            gst_ = str(g("supplier_gstin") or "").strip()
            if not gst_ or "gstin" in gst_.lower() or gst_.lower() in ("total",):
                continue
            try:
                kind = "INV"
                if credit:
                    kind = "DBN" if str(g("doc_kind") or "C").strip().upper().startswith("D") else "CRN"
                d = g("date")
                doc_date = d.date() if isinstance(d, datetime) else _date(d)
                out.docs.append(GstDoc(
                    "2b", f"{ws.title} row {n}", gst_, str(g("supplier_name") or ""), kind, str(g("number") or ""), doc_date,
                    taxable=_d(g("taxable")), igst=_d(g("igst")), cgst=_d(g("cgst")), sgst=_d(g("sgst")), cess=_d(g("cess")),
                    value=_d(g("value")), pos=str(g("pos") or "")[:2],
                    reverse_charge=str(g("reverse_charge") or "N").strip().upper().startswith("Y"),
                    itc_available=(str(g("itc") or "").strip()[:1].upper() or None), itc_reason=str(g("reason") or ""),
                    period=str(g("period") or "")))
            except ValueError as e:
                out.problems.append(f"sheet {ws.title!r} row {n}: {e}")
    if not seen:
        raise Gstr2bError("This isn't a GSTR-2B Excel file: no sheet named B2B or B2B-CDNR.")
    return out


def _find_header(rows: list[list]) -> tuple[list[str], int] | None:
    for i, row in enumerate(rows[:15]):
        names = [_norm(c) for c in row]
        if i > 0:  # a two-row header: the row above supplies the names the lower row leaves empty
            names = [n or _norm(p) for n, p in zip(names, rows[i - 1] + [None] * len(names))]
        if "gstin of supplier" in names and any(x in names for x in ("invoice number", "note number", "invoice no", "note no")):
            return names, i + 1
    return None


def read(data: bytes, filename: str) -> Gstr2bRead:
    ext = Path(filename or "").suffix.lower()
    if ext == ".json":
        return read_json(data)
    if ext in (".xlsx", ".xlsm"):
        return read_excel(data, filename)
    raise Gstr2bError("The GSTR-2B file must be the portal's JSON (.json) or Excel (.xlsx).")
