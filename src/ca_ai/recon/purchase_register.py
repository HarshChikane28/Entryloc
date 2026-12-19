"""Read an uploaded purchase register (CSV or Excel) into GST documents."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal

from ..journals.model import MAX_LISTED_REJECTED, JournalFileError
from ..journals.sources.ledger_file import _rows, cell_text, find_header
from ..money import parse_amount_checked
from .gst_match import ZERO, GstDoc

ROLES: dict[str, list[str]] = {
    "supplier_gstin": ["gstin of supplier", "supplier gstin", "party gstin", "gstin/uin", "gstin"],
    "supplier_name": ["supplier name", "party name", "trade/legal name", "name"],
    "number": ["supplier invoice no", "invoice number", "invoice no", "bill no", "reference no", "ref no", "document number",
               "note number"],
    "date": ["supplier invoice date", "invoice date", "bill date", "document date", "note date", "ref date"],
    "doc_type": ["document type", "doc type", "type"],
    "taxable": ["taxable value", "taxable amount", "assessable value"],
    "igst": ["igst", "integrated tax"], "cgst": ["cgst", "central tax"],
    "sgst": ["sgst", "utgst", "sgst/utgst", "state/ut tax", "state tax"], "cess": ["cess"],
    "value": ["invoice value", "total", "gross amount", "bill amount"],
    "voucher_no": ["voucher no", "vch no"], "voucher_date": ["voucher date", "vch date"],
    "reverse_charge": ["reverse charge", "rcm"],
    "pos": ["place of supply", "pos"],
}
DOC_TYPES = {"invoice": "INV", "inv": "INV", "tax invoice": "INV", "purchase": "INV", "bill": "INV", "credit note": "CRN",
             "crn": "CRN", "cn": "CRN", "debit note": "DBN", "dbn": "DBN", "dn": "DBN"}
MAX_DATE_TEXT = 40
TOTAL_LABELS = ("total", "grand total", "sub total", "subtotal", "sub-total", "totals", "net total", "report total")


@dataclass
class RegisterRead:
    docs: list[GstDoc]
    problems: list[str] = field(default_factory=list)
    rejected: list[str] = field(default_factory=list)
    rejected_total: int = 0
    roles: dict[str, str] = field(default_factory=dict)


def _date(cell, order: str = "dmy") -> date | None:
    if cell is None or cell == "":
        return None
    if isinstance(cell, datetime):
        return cell.date()
    if isinstance(cell, date):
        return cell
    text = str(cell).strip()
    for fmt in (("%Y-%m-%d", "%d-%m-%Y", "%d/%m/%Y", "%d-%b-%Y", "%d.%m.%Y") if order == "dmy" else
                ("%Y-%m-%d", "%m/%d/%Y", "%m-%d-%Y", "%d-%b-%Y")):
        try:
            return datetime.strptime(text, fmt).date()
        except ValueError:
            pass
    raise ValueError(f"'{text[:MAX_DATE_TEXT]}' isn't a date Entryloc reads (use 2026-03-31 or 31/03/2026)")


def _is_total_row(row, found: dict[str, int]) -> bool:
    """A Total / Grand total line at the foot of a register: no invoice number and a total-like label in a text column."""
    num = found.get("number")
    if num is not None and num < len(row) and cell_text(row[num]):
        return False
    for role in ("supplier_name", "supplier_gstin", "doc_type", "voucher_no"):
        i = found.get(role)
        if i is not None and i < len(row) and cell_text(row[i]).casefold().strip(" :.") in TOTAL_LABELS:
            return True
    return any(cell_text(c).casefold().strip(" :.") in TOTAL_LABELS for c in row[:3])


def read_register(data: bytes, filename: str, column_map: dict[str, str] | None = None) -> RegisterRead:
    info: dict = {}
    rows = _rows(data, filename, info)
    try:
        hdr_i, found = find_header(rows, ROLES, 3)
    except JournalFileError:
        raise JournalFileError("This doesn't look like a purchase register: no header row with columns such as supplier GSTIN, "
                               "invoice number, invoice date and taxable value.") from None
    header = rows[hdr_i]
    if "number" not in found or ("supplier_gstin" not in found and "supplier_name" not in found):
        have = ", ".join(f"{r} = '{cell_text(header[i])}'" for r, i in found.items()) or "none"
        raise JournalFileError(f"The purchase register needs a supplier GSTIN column and an invoice number column. "
                               f"Columns recognised: {have}.")
    out = RegisterRead([], roles={r: cell_text(header[i]) for r, i in found.items()})
    if "taxable" not in found:
        out.problems.append("no taxable value column was found; amounts will not agree with GSTR-2B")
    skipped_totals: list[int] = []
    for n, row in enumerate(rows[hdr_i + 1:], hdr_i + 2 + info.get("skipped", 0)):
        if not any(cell_text(c) for c in row):
            continue
        if _is_total_row(row, found):
            skipped_totals.append(n)
            continue

        def g(role):
            i = found.get(role)
            return row[i] if i is not None and i < len(row) else None
        try:
            kind_text = cell_text(g("doc_type")).casefold()
            kind = DOC_TYPES.get(kind_text, "INV")
            if kind_text and kind_text not in DOC_TYPES:
                out.problems.append(f"row {n}: document type {kind_text!r} was read as an invoice")

            def amt(role):
                v = g(role)
                return ZERO if v is None or cell_text(v) == "" else parse_amount_checked(v)[0]
            number = cell_text(g("number"))
            flags = () if number else ("no_supplier_invoice_number",)
            vno = cell_text(g("voucher_no"))
            d = _date(g("date"))
            doc = GstDoc("books", f"row {n}", cell_text(g("supplier_gstin")), cell_text(g("supplier_name")), kind,
                         number or vno, d, taxable=amt("taxable"), igst=amt("igst"), cgst=amt("cgst"), sgst=amt("sgst"),
                         cess=amt("cess"), value=amt("value"), pos=cell_text(g("pos"))[:2],
                         reverse_charge=cell_text(g("reverse_charge")).casefold() in ("yes", "y", "true", "1"),
                         period=d.strftime("%Y-%m") if d else "", voucher_no=vno, voucher_date=_date(g("voucher_date")),
                         flags=flags)
        except ValueError as e:
            out.rejected_total += 1
            if len(out.rejected) < MAX_LISTED_REJECTED:
                out.rejected.append(f"row {n}: {e}")
            continue
        if not doc.supplier_gstin:
            out.problems.append(f"row {n}: no supplier GSTIN (an unregistered supplier has no input tax credit)")
        out.docs.append(doc)
    # a footer whose label was lost: no invoice number and amounts equal to the sums of the rows above it
    while (out.docs and not out.docs[-1].number_strict and not out.docs[-1].supplier_gstin and out.docs[-1].date is None
           and len(out.docs) > 1):
        last, rest = out.docs[-1], out.docs[:-1]
        if last.taxable != ZERO and all(getattr(last, h) == sum((getattr(d, h) for d in rest), ZERO) for h in ("taxable", "igst", "cgst", "sgst", "cess")):
            out.docs.pop()
            skipped_totals.append(int(last.ref.split()[-1]) if last.ref.split()[-1].isdigit() else 0)
        else:
            break
    if skipped_totals:
        rows_txt = ", ".join(str(n) for n in skipped_totals[:5] if n)
        out.problems.append(f"{len(skipped_totals)} total row(s) were skipped, not read as invoices" + (f" (row {rows_txt})" if rows_txt else ""))
    if not out.docs and not out.rejected_total:
        raise JournalFileError("The purchase register has no rows under its header.")
    return out
