"""Make the synthetic samples for GST/VAT reconciliation: Riverside Components Pvt Ltd (India, GSTR-2B) and Northgate
Trading Ltd (UK, VAT return). Every name is fictitious.

Deterministic. Run it once; the output is committed under src/ca_ai/samples/reconciliation/. A test regenerates it into a
temporary folder and checks the files are byte-identical (the .xlsx files are compared by their cell contents, since the
zip container carries timestamps).

    python scripts/make_recon_samples.py [output folder]

The expected results come from the case list in this file (what each planted case should become), not from running the
matcher.
"""
from __future__ import annotations

import hashlib
import io
import json
import sys
from decimal import Decimal
from pathlib import Path

CLIENT_GSTIN, PERIOD = "27AAACR5055K1Z7", "032026"
BANNER = "SYNTHETIC SAMPLE DATA: Riverside Components Pvt Ltd and every name in this file are fictitious. Made by scripts/make_recon_samples.py."
UK_BANNER = ("# SYNTHETIC SAMPLE DATA: Northgate Trading Ltd and every name in this file are fictitious. "
             "Made by scripts/make_recon_samples.py.")
S = {"Eastgate Supplies": "27AABCE1111F1ZD", "Hillview Metals": "29AAACH2222G1ZZ", "Lakeside Plastics": "24AABCL3333H1ZW",
     "Northfield Logistics": "27AAFCN4444J1Z9", "Oakridge Tools": "33AABCO5555K1ZB", "Pinecrest MH": "27AACCP6666L1ZU",
     "Pinecrest KA": "29AACCP6666L1ZQ", "Brookside Services": "27AAGCB7777M1ZX"}
NAME = {"Pinecrest MH": "Pinecrest Traders", "Pinecrest KA": "Pinecrest Traders"}


def doc(sup, kind, number, date, taxable, igst="0", cgst="0", sgst="0", value=None, voucher=None, itc="Y", rsn=""):
    tax = Decimal(igst) + Decimal(cgst) + Decimal(sgst)
    return {"sup": sup, "gstin": S[sup], "name": NAME.get(sup, sup), "kind": kind, "number": number, "date": date,
            "taxable": taxable, "igst": igst, "cgst": cgst, "sgst": sgst,
            "value": value or f"{Decimal(taxable) + tax:.2f}", "voucher": voucher, "itc": itc, "rsn": rsn}


# (case, books document or None, 2B document or None, expected bucket, expected flags)
CASES = [
    ("C1", doc("Eastgate Supplies", "INV", "ES/2025-26/0412", "2026-03-03", "50000.00", cgst="4500.00", sgst="4500.00", voucher="PUR-31"),
     doc("Eastgate Supplies", "INV", "ES/2025-26/0412", "2026-03-03", "50000.00", cgst="4500.00", sgst="4500.00"), "MATCHED", []),
    ("C2", doc("Hillview Metals", "INV", "HM-1187", "2026-03-07", "22400.00", igst="4032.00", voucher="PUR-32"),
     doc("Hillview Metals", "INV", "HM1187", "2026-03-07", "22400.00", igst="4032.00"), "MATCHED", []),
    ("C3", doc("Lakeside Plastics", "INV", "LP/778", "2026-03-10", "15000.00", igst="2700.00", voucher="PUR-33"),
     doc("Lakeside Plastics", "INV", "LP/778", "2026-03-10", "15000.00", igst="1800.00"), "AMOUNT_DIFFERS", []),
    ("C4", doc("Northfield Logistics", "INV", "NL-5521", "2026-03-18", "8000.00", cgst="720.00", sgst="720.00", voucher="PUR-34"),
     None, "IN_BOOKS_NOT_IN_2B", []),
    ("C5", None, doc("Oakridge Tools", "INV", "OT/3390", "2026-03-21", "12500.00", igst="2250.00"), "IN_2B_NOT_IN_BOOKS", []),
    ("C6", doc("Northfield Logistics", "INV", "NL/0098/2025-26", "2026-03-12", "4000.00", cgst="360.00", sgst="360.00", voucher="PUR-35"),
     doc("Northfield Logistics", "INV", "NL-98", "2026-03-12", "4000.00", cgst="360.00", sgst="360.00"), "PROBABLE_MATCH", []),
    ("C7", doc("Pinecrest MH", "INV", "PT-2044", "2026-03-14", "30000.00", igst="5400.00", voucher="PUR-36"),
     doc("Pinecrest KA", "INV", "PT-2044", "2026-03-14", "30000.00", igst="5400.00"), "GSTIN_MISMATCH", ["same_pan", "tax_type_vs_state"]),
    ("C8a", doc("Hillview Metals", "INV", "HM-1190", "2026-03-20", "6000.00", igst="1080.00", voucher="PUR-41"),
     doc("Hillview Metals", "INV", "HM-1190", "2026-03-20", "6000.00", igst="1080.00"), "MATCHED", []),
    ("C8b", doc("Hillview Metals", "INV", "HM-1190", "2026-03-20", "6000.00", igst="1080.00", voucher="PUR-42"),
     None, "DUPLICATE_IN_BOOKS", []),
    ("C9", doc("Eastgate Supplies", "CRN", "ES-CN-07", "2026-03-25", "2000.00", cgst="180.00", sgst="180.00", voucher="PUR-43"),
     doc("Eastgate Supplies", "CRN", "ES-CN-07", "2026-03-25", "2000.00", cgst="180.00", sgst="180.00"), "MATCHED", []),
    ("C10", doc("Lakeside Plastics", "INV", "LP/781", "2026-03-26", "5000.00", igst="900.00", voucher="PUR-44"),
     doc("Lakeside Plastics", "INV", "LP/781", "2026-03-26", "5000.00", igst="900.00", itc="N", rsn="P"), "MATCHED",
     ["itc_not_available_in_2b"]),
    ("C11", doc("Oakridge Tools", "INV", "OT/3391", "2026-03-27", "9999.60", igst="1799.93", value="11799.53", voucher="PUR-45"),
     doc("Oakridge Tools", "INV", "OT/3391", "2026-03-27", "10000.00", igst="1800.00", value="11800.00"), "MATCHED", ["rounding"]),
    ("C12", doc("Eastgate Supplies", "INV", "ES/2025-26/0430", "2026-03-28", "1000.00", cgst="90.00", sgst="90.00", voucher="PUR-46"),
     doc("Eastgate Supplies", "INV", "ES/2025-26/0430", "2026-03-27", "1000.00", cgst="90.00", sgst="90.00"), "MATCHED", ["date_differs"]),
    ("C13", doc("Brookside Services", "INV", "BS-101", "2026-03-24", "3000.00", cgst="270.00", sgst="270.00", voucher="PUR-47"),
     None, "IN_BOOKS_NOT_IN_2B", ["invalid_gstin"]),
]
EXPECTED_AT_RISK = "9360.00"
REGISTER_HEADER = ["Voucher No", "Voucher Date", "Supplier GSTIN", "Supplier Name", "Supplier Invoice No", "Supplier Invoice Date",
                   "Document Type", "Taxable Value", "IGST", "CGST", "SGST", "Cess", "Invoice Value"]
B2B_HEADER = ["GSTIN of supplier", "Trade/Legal name", "Invoice number", "Invoice type", "Invoice Date", "Invoice Value (₹)",
              "Place of supply", "Supply Attract Reverse Charge", "Taxable Value (₹)", "Integrated Tax(₹)", "Central Tax(₹)",
              "State/UT Tax(₹)", "Cess(₹)", "GSTR-1/IFF/GSTR-5 Period", "ITC Availability", "Reason"]
CDNR_HEADER = ["GSTIN of supplier", "Trade/Legal name", "Note number", "Note type", "Note Date", "Note Value (₹)", "Place of supply",
               "Supply Attract Reverse Charge", "Taxable Value (₹)", "Integrated Tax(₹)", "Central Tax(₹)", "State/UT Tax(₹)",
               "Cess(₹)", "GSTR-1/IFF/GSTR-5 Period", "ITC Availability", "Reason"]


def _ddmmyyyy(iso: str) -> str:
    y, m, d = iso.split("-")
    return f"{d}-{m}-{y}"


def gstr2b_json() -> str:
    b2b: dict[str, dict] = {}
    cdnr: dict[str, dict] = {}
    for _, _, t, _, _ in CASES:
        if t is None:
            continue
        sup = b2b if t["kind"] == "INV" else cdnr
        node = sup.setdefault(t["gstin"], {"ctin": t["gstin"], "trdnm": t["name"], "supprd": "022026", "inv" if t["kind"] == "INV" else "nt": []})
        item = {"num": 1, "rt": 18, "txval": float(t["taxable"]), "igst": float(t["igst"]), "cgst": float(t["cgst"]),
                "sgst": float(t["sgst"]), "cess": 0}
        common = {"dt": _ddmmyyyy(t["date"]), "val": float(t["value"]), "pos": "27", "rev": "N", "itcavl": t["itc"],
                  "items": [item]}
        if t["rsn"]:
            common["rsn"] = t["rsn"]
        if t["kind"] == "INV":
            node["inv"].append({"inum": t["number"], "typ": "R", **common})
        else:
            node["nt"].append({"ntnum": t["number"], "typ": "C", **common})
    doc_ = {"_synthetic": "Riverside Components Pvt Ltd is fictitious",
            "data": {"gstin": CLIENT_GSTIN, "rtnprd": PERIOD, "version": "1.0", "gendt": "13-04-2026",
                     "docdata": {"b2b": list(b2b.values()), "cdnr": list(cdnr.values()),
                                 "isd": [], "impg": [], "b2ba": [], "cdnra": []}}}
    return json.dumps(doc_, indent=1, ensure_ascii=False) + "\n"


def _workbook(sheets: dict[str, list[list]], banner: str | None = None) -> bytes:
    import openpyxl
    wb = openpyxl.Workbook()
    wb.remove(wb.active)
    for name, rows in sheets.items():
        ws = wb.create_sheet(name)
        for r in rows:
            ws.append(r)
    wb.properties.creator = "Entryloc sample generator"
    wb.properties.created = wb.properties.modified = __import__("datetime").datetime(2026, 4, 13)
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def _n(x):
    return float(x)


def gstr2b_xlsx() -> bytes:
    def row(t, credit=False):
        return [t["gstin"], t["name"], t["number"], "C" if credit else "Regular", _ddmmyyyy(t["date"]), _n(t["value"]), "27-Maharashtra",
                "No", _n(t["taxable"]), _n(t["igst"]), _n(t["cgst"]), _n(t["sgst"]), 0, "Feb-26", "Yes" if t["itc"] == "Y" else "No" if t["itc"] == "N" else "Temporary", t["rsn"]]
    inv = [t for _, _, t, _, _ in CASES if t and t["kind"] == "INV"]
    crn = [t for _, _, t, _, _ in CASES if t and t["kind"] != "INV"]
    top = [BANNER] + [""] * 15
    group = ["", "", "Invoice details", "", "", "", "", "", "Amount of tax", "", "", "", "", "", "", ""]
    return _workbook({"Read me": [[BANNER], ["GSTR-2B"], ["GSTIN", CLIENT_GSTIN], ["Return period", PERIOD]],
                      "B2B": [top, group, B2B_HEADER, *[row(t) for t in inv]],
                      "B2B-CDNR": [top, group, CDNR_HEADER, *[row(t, True) for t in crn]]})


def register_rows() -> list[list]:
    rows = []
    for _, b, _, _, _ in CASES:
        if b is None:
            continue
        rows.append([b["voucher"], b["date"], b["gstin"], b["name"], b["number"], b["date"], "Credit note" if b["kind"] == "CRN" else "Invoice",
                     _n(b["taxable"]), _n(b["igst"]), _n(b["cgst"]), _n(b["sgst"]), 0, _n(b["value"])])
    return rows


def register_xlsx() -> bytes:
    return _workbook({"Purchase register": [[BANNER] + [""] * 12, REGISTER_HEADER, *register_rows()]})


# ---- UK
UK_GL_HEADER = ("journal_id,line_no,posting_date,entry_date,document_date,journal_type,source,document_ref,account_code,account_name,"
                "debit,credit,description,entered_by,account_class")
ACCOUNTS = {"1000": ("Bank Current Account", "cash"), "1100": ("Trade Debtors", "receivable"), "2100": ("Trade Creditors", "payable"),
            "2200": ("VAT Control", "tax"), "4000": ("Sales", "revenue"), "5000": ("Purchases", "expense"),
            "6000": ("Wages and Salaries", "expense"), "6300": ("Office Costs", "expense")}
UK_JOURNALS = [
    ("SI-1001", "2026-01-12", "SI", [("1100", "12000.00", ""), ("4000", "", "10000.00"), ("2200", "", "2000.00")], "Sales invoice SI-1001"),
    ("SI-1002", "2026-02-09", "SI", [("1100", "6030.00", ""), ("4000", "", "5025.00"), ("2200", "", "1005.00")], "Sales invoice SI-1002"),
    ("SI-1003", "2026-03-16", "SI", [("1100", "2400.00", ""), ("4000", "", "2000.00"), ("2200", "", "400.00")], "Sales invoice SI-1003"),
    ("SI-1004", "2026-03-18", "SI", [("1100", "3000.00", ""), ("4000", "", "3000.00")], "Zero-rated export SI-1004"),
    ("PI-2001", "2026-01-20", "PI", [("5000", "4000.00", ""), ("2200", "800.00", ""), ("2100", "", "4800.00")], "Purchase invoice PI-2001"),
    ("PI-2002", "2026-02-17", "PI", [("6300", "750.00", ""), ("2200", "150.00", ""), ("2100", "", "900.00")], "Purchase invoice PI-2002"),
    ("PI-2003", "2026-03-10", "PI", [("5000", "1200.00", ""), ("2200", "240.00", ""), ("2100", "", "1440.00")], "Purchase invoice PI-2003"),
    ("PY-3001", "2026-02-06", "PY", [("2200", "2315.40", ""), ("1000", "", "2315.40")], "VAT paid to HMRC"),
    ("PY-3002", "2026-01-30", "PY", [("6000", "8000.00", ""), ("1000", "", "8000.00")], "Wages"),
    ("JNL-4001", "2026-03-25", "JNL", [("2200", "60.00", ""), ("6300", "", "60.00")], "VAT adjustment"),
]
BOXES = {1: "3405.00", 2: "0.00", 3: "3405.00", 4: "1190.00", 5: "2215.00", 6: "20025", 7: "5950", 8: "0", 9: "0"}
MTD_NAMES = {1: "vatDueSales", 2: "vatDueAcquisitions", 3: "totalVatDue", 4: "vatReclaimedCurrPeriod", 5: "netVatDue",
             6: "totalValueSalesExVAT", 7: "totalValuePurchasesExVAT", 8: "totalValueGoodsSuppliedExVAT", 9: "totalAcquisitionsExVAT"}


def uk_gl() -> str:
    lines = [UK_BANNER, UK_GL_HEADER]
    for jid, d, jt, ls, narr in UK_JOURNALS:
        for n, (acct, dr, cr) in enumerate(ls, 1):
            name, cls = ACCOUNTS[acct]
            lines.append(f"{jid},{n},{d},{d},{d},{jt},{'manual' if jt == 'JNL' else jt.lower()},{jid},{acct},{name},{dr},{cr},{narr},jsmith,{cls}")
    return "\n".join(lines) + "\n"


def boxes_csv(box3: str = "3405.00") -> str:
    vals = {**BOXES, 3: box3}
    return "box,value\n" + "".join(f"{n},{vals[n]}\n" for n in range(1, 10))


def boxes_mtd() -> str:
    return json.dumps({"_synthetic": "Northgate Trading Ltd is fictitious", **{MTD_NAMES[n]: float(BOXES[n]) for n in range(1, 10)}}, indent=1) + "\n"


def expected() -> dict:
    items = []
    for case, b, t, bucket, flags in CASES:
        items.append({"case": case, "bucket": bucket, "flags": flags,
                      "books": b["number"] if b else None, "gstr2b": t["number"] if t else None,
                      "voucher": b["voucher"] if b else None})
    counts: dict[str, int] = {}
    for it in items:
        counts[it["bucket"]] = counts.get(it["bucket"], 0) + 1
    return {
        "recon_version": "rc-1", "synthetic": "Riverside Components Pvt Ltd and Northgate Trading Ltd are fictitious",
        "india": {"client_gstin": CLIENT_GSTIN, "return_period": PERIOD, "counts": {k: counts.get(k, 0) for k in (
            "MATCHED", "AMOUNT_DIFFERS", "IN_BOOKS_NOT_IN_2B", "IN_2B_NOT_IN_BOOKS", "PROBABLE_MATCH", "GSTIN_MISMATCH",
            "DUPLICATE_IN_BOOKS", "DUPLICATE_IN_2B")}, "itc_at_risk": EXPECTED_AT_RISK, "items": items},
        "uk": {"period": ["2026-01-01", "2026-03-31"], "arithmetic_ok": True,
               "boxes": {"1": {"ledger": "3405.00", "difference": "0.00", "status": "ties"},
                         "3": {"ledger": "3405.00", "difference": "0.00", "status": "ties"},
                         "4": {"ledger": "1250.00", "difference": "-60.00", "status": "differs"},
                         "5": {"ledger": "2155.00", "difference": "60.00", "status": "differs"},
                         "6": {"ledger": "20025.00", "difference": "0.00", "status": "ties"},
                         "7": {"ledger": "5890.00", "difference": "60.00", "status": "informational"},
                         "2": {"status": "not_compared"}, "8": {"status": "not_compared"}, "9": {"status": "not_compared"}},
               "settlements": ["PY-3001"], "no_vat": ["PY-3002"], "unclassified": [],
               "bad_arith_message": "Box 3 should be Box 1 + Box 2 = 3405.00"},
    }


def csv_register_text() -> str:
    import csv
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\n")
    for r in (REGISTER_HEADER, *register_rows()):
        w.writerow(r)
    return buf.getvalue()


README = """# Synthetic samples for GST/VAT reconciliation

SYNTHETIC SAMPLE DATA. Riverside Components Pvt Ltd (India) and Northgate Trading Ltd (UK) are fictitious, and so is every
supplier. Made by `scripts/make_recon_samples.py`; the expected results are in `expected_results.json`.

India: `riverside_gstr2b_032026_SYNTHETIC.json` (or the same data as `.xlsx`, portal-like layout) against
`riverside_purchase_register_032026_SYNTHETIC.xlsx` (the same register as `.csv`). Thirteen planted cases: 7 matched, 1 amount
difference, 2 in the books but not in GSTR-2B, 1 in GSTR-2B but not in the books, 1 probable match, 1 GSTIN mismatch, 1
duplicate in the books. Input tax credit at risk: 9,360.00. One supplier GSTIN (Brookside Services) is deliberately wrong.

UK: `northgate_vat_q4_gl_SYNTHETIC.csv` with `northgate_vat_q4_boxes_SYNTHETIC.csv` (or `..._mtd_SYNTHETIC.json`). The return leaves
the 60.00 VAT adjustment JNL-4001 out of box 4, so boxes 4, 5 and (informationally) 7 differ by 60.00.
`northgate_vat_q4_boxes_bad_arith_SYNTHETIC.csv` has box 3 = 3,400.00, so the arithmetic check fails.
"""


def generate(out: Path) -> dict[str, str]:
    out.mkdir(parents=True, exist_ok=True)
    files = {
        "README.md": README.encode("utf-8"),
        "riverside_gstr2b_032026_SYNTHETIC.json": gstr2b_json().encode("utf-8"),
        "riverside_gstr2b_032026_SYNTHETIC.xlsx": gstr2b_xlsx(),
        "riverside_purchase_register_032026_SYNTHETIC.xlsx": register_xlsx(),
        "riverside_purchase_register_032026_SYNTHETIC.csv": csv_register_text().encode("utf-8"),
        "northgate_vat_q4_gl_SYNTHETIC.csv": uk_gl().encode("utf-8"),
        "northgate_vat_q4_boxes_SYNTHETIC.csv": boxes_csv().encode("utf-8"),
        "northgate_vat_q4_boxes_mtd_SYNTHETIC.json": boxes_mtd().encode("utf-8"),
        "northgate_vat_q4_boxes_bad_arith_SYNTHETIC.csv": boxes_csv("3400.00").encode("utf-8"),
        "expected_results.json": (json.dumps(expected(), indent=1) + "\n").encode("utf-8"),
    }
    hashes = {}
    for name, data in files.items():
        (out / name).write_bytes(data)
        hashes[name] = hashlib.sha256(data).hexdigest()
    return hashes


if __name__ == "__main__":
    target = Path(sys.argv[1]) if len(sys.argv) > 1 else Path(__file__).resolve().parents[1] / "src" / "ca_ai" / "samples" / "reconciliation"
    for name, digest in generate(target).items():
        print(f"{digest}  {name}")
