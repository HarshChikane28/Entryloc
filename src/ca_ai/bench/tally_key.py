"""Answer key for test v2, built straight from Tally Solutions' official sample Excel files.

Nothing is invented: every expected value is a cell from a file. Each in-scope file has a column map written
by hand from its header row (below). The agent never sees these maps; it has to work out each layout itself.
The normalisation rules are saved with the key so anyone can check them.

Usage: python -m ca_ai.bench.tally_key <files folder> <output folder>
"""
from __future__ import annotations

import json
import sys
from datetime import date, datetime
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path

KEY_RULES = [
    "Amounts are rounded to 2 decimals (the files carry float noise such as 2240.8199999999997).",
    "Text is trimmed and inner runs of spaces collapse to one (headers carry non-breaking spaces).",
    "A row with an empty Name (ledgers) or an empty date (vouchers) continues the record above it.",
    "Amount in Same Column: negative = Cr, positive = Dr. Its twin file 'Ledger amount in two columns' lists the "
    "same vouchers with separate Dr and Cr columns, which shows the convention.",
    "Ledger with GSTIN has no group column, so the group is not graded for that file.",
    "Sales Voucher without Inventory names only the party ledger; its sales and tax legs are graded by amount "
    "and side, not by ledger name.",
    "Files without a voucher-type column (Amount in Same Column, Ledger amount in two columns) are not graded "
    "on voucher type.",
    "TallyPrime educational mode accepts vouchers dated only the 1st, 2nd or 31st of a month (it refused "
    "30 April in run 2). Vouchers on other dates are marked educational_blocked and left out of the score.",
    "Educational mode refuses opening-bill dates on other days too (seen in the 2026-11-07 probes: Tally says "
    "'Bill date is missing' and rejects the whole ledger). Such bills are marked educational_blocked.",
]

VOUCHER_FILES = {
    "Vouchers in Default Template.xlsx": {
        "date": "Voucher Date", "vtype": "Voucher Type Name", "number": "Voucher Number",
        "ledger": "Ledger Name", "amount": "Ledger Amount", "drcr": "Ledger Amount Dr/Cr"},
    "Vouchers with Bank Allocations in Multiple Rows.xlsx": {
        "date": "Date", "vtype": "Voucher Type", "number": "Invoice Number", "ledger": "Ledger Name",
        "amount": "Ledger Amt", "drcr": "DrCr",
        "bank": {"transaction_type": "Transaction Type", "instrument_number": "Inst No.",
                 "instrument_date": "Inst Date", "favouring_name": "Favouring Name", "remarks": "Remarks",
                 "cross_using": "Cross Using", "account_number": "A/c No.", "bank_name": "Bank Name",
                 "ifsc": "IFS Code"}},
    "Amount in Same Column.xlsx": {"date": "Vch Date", "number": "Num", "ledger": "Ledger Name",
                                   "signed_amount": "Amount"},
    "Ledger amount in two columns.xlsx": {"date": "Vch Date", "number": "Num", "ledger": "Ledger Name",
                                          "dr": "Dr", "cr": "Cr"},
}
SALES_COLUMN_FILES = {
    "Sales Voucher without Inventory in multiple Columns.xlsx": {
        "date": "Date", "vtype": "Voucher Type", "number": "Invoice Number", "party": "Party Name",
        "total": "Invoice Value", "legs_cr": ["Sales Amount", "SGST", "CGST"]},
}
_OPENING = {"group": "Group Name", "opening_balance": "Ledger - Opening Balance",
            "opening_drcr": "Ledger Opening Balance - Dr/Cr", "bill_date": "Bill - Date", "bill_name": "Bill - Name",
            "bill_amount": "Bill - Amount", "bill_drcr": "Bill Amount - Dr/Cr", "address": "Address",
            "state": "State", "country": "Country", "pincode": "Pincode"}
LEDGER_FILES = {
    "Ledgers in Default Template.xlsx": {"name": "Name", **_OPENING},
    "Ledger with opening balance and multiple bill wise details.xlsx": {"name": "Name", **_OPENING},
    "Bank Ledger with bank details.xlsx": {
        "name": "Name", "group": "Group Name", "bank_account_holder": "Bank Account Details - A/c Holder's Name",
        "bank_account_number": "Bank Account Details - A/c No.", "bank_ifsc": "Bank Account Details - IFS Code",
        "bank_name": "Bank Account Details - Bank Name", "bank_branch": "Bank Account Details - Branch"},
    "Party Ledgers with bank details.xlsx": {
        "name": "Name", "group": "Group Name", "party_bank_ref": "Bank Details - Ref ID",
        "party_bank_transaction_type": "Bank Details - Transaction Type",
        "party_bank_account_number": "Bank Details - A/c No.", "party_bank_ifsc": "Bank Details - IFS Code",
        "party_bank_name": "Bank Details - Bank Name"},
    "Ledger with GSTIN.xlsx": {"name": "Customer Name", "gstin": "GSTIN",
                               "gst_registration_type": "Registeration Type"},
    "Ledger data in specific field.xlsx": {"name": "Name", "group": "Group Name", "pan": "PAN/IT No."},
    "Ledger-in-Hindi.xlsx": {"name": "Name", "group": "Group Name", "alias": "Alias"},
}


def money(value) -> str:
    return str(Decimal(str(value)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))


def text(value) -> str:
    return " ".join(str(value).split()) if value is not None else ""


def day(value) -> str:
    if isinstance(value, datetime):
        return value.date().isoformat()
    if isinstance(value, date):
        return value.isoformat()
    return text(value)


def educational_ok(iso_date: str) -> bool:
    """TallyPrime educational mode takes the 1st, 2nd or 31st only: it refused 30 April in run 2 (2026-11-07)."""
    return date.fromisoformat(iso_date).day in (1, 2, 31)


def read_sheet(path: Path) -> tuple[list[str], list[list]]:
    import openpyxl

    wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
    ws = next(s for s in wb.worksheets if "read me" not in s.title.lower())
    rows = [list(r) for r in ws.iter_rows(values_only=True) if any(c not in (None, "") for c in r)]
    wb.close()
    return [text(c) for c in rows[0]], rows[1:]


def _get(row: list, header: list[str], name: str):
    i = header.index(name)  # an exact header name: a missing one is a mistake in this key, so let it fail
    return row[i] if i < len(row) else None


def voucher_key(path: Path, spec: dict) -> list[dict]:
    header, rows = read_sheet(path)
    vouchers: list[dict] = []
    for row in rows:
        if _get(row, header, spec["date"]) not in (None, ""):
            iso = day(_get(row, header, spec["date"]))
            vouchers.append({"date": iso, "number": text(_get(row, header, spec["number"])),
                             "vtype": text(_get(row, header, spec["vtype"])) if "vtype" in spec else None,
                             "entries": [], "bank_allocation": None, "educational_blocked": not educational_ok(iso)})
        v = vouchers[-1]
        ledger = text(_get(row, header, spec["ledger"]))
        if "signed_amount" in spec:
            raw = Decimal(str(_get(row, header, spec["signed_amount"])))
            amount, side = money(abs(raw)), ("Cr" if raw < 0 else "Dr")
        elif "dr" in spec:
            dr, cr = _get(row, header, spec["dr"]), _get(row, header, spec["cr"])
            amount, side = (money(dr), "Dr") if dr not in (None, "") else (money(cr), "Cr")
        else:
            amount, side = money(_get(row, header, spec["amount"])), text(_get(row, header, spec["drcr"]))
        v["entries"].append({"ledger": ledger, "amount": amount, "drcr": side})
        bank = spec.get("bank")
        if bank and _get(row, header, bank["transaction_type"]) not in (None, ""):
            alloc = {"ledger": ledger}
            for key, column in bank.items():
                value = _get(row, header, column)
                if value not in (None, ""):
                    alloc[key] = day(value) if key == "instrument_date" else text(value)
            v["bank_allocation"] = alloc
    return vouchers


def sales_columns_key(path: Path, spec: dict) -> list[dict]:
    header, rows = read_sheet(path)
    vouchers = []
    for row in rows:
        iso = day(_get(row, header, spec["date"]))
        legs = [{"ledger": None, "role": column, "amount": money(_get(row, header, column)), "drcr": "Cr"}
                for column in spec["legs_cr"]]
        vouchers.append({"date": iso, "number": text(_get(row, header, spec["number"])),
                         "vtype": text(_get(row, header, spec["vtype"])),
                         "entries": [{"ledger": text(_get(row, header, spec["party"])),
                                      "amount": money(_get(row, header, spec["total"])), "drcr": "Dr"}, *legs],
                         "bank_allocation": None, "educational_blocked": not educational_ok(iso)})
    return vouchers


def ledger_key(path: Path, spec: dict) -> list[dict]:
    header, rows = read_sheet(path)
    ledgers: list[dict] = []
    for row in rows:
        name = text(_get(row, header, spec["name"]))
        if name:
            ledgers.append({"name": name, "fields": {}})
        if not ledgers:
            continue
        fields = ledgers[-1]["fields"]
        for key, column in spec.items():
            if key == "name" or key.startswith("bill_") or key == "opening_drcr":
                continue
            value = _get(row, header, column)
            if value in (None, ""):
                continue
            if key == "opening_balance":
                fields["opening_balance"] = f"{money(value)} {text(_get(row, header, spec['opening_drcr']))}"
            elif key in ("address", "alias"):
                fields.setdefault(key + "es" if key == "address" else "aliases", []).append(text(value))
            else:
                fields[key] = text(value)
        if "bill_name" in spec and _get(row, header, spec["bill_name"]) not in (None, ""):
            bill_date = day(_get(row, header, spec["bill_date"]))
            fields.setdefault("bills", []).append({
                "date": bill_date, "name": text(_get(row, header, spec["bill_name"])),
                "amount": money(_get(row, header, spec["bill_amount"])), "drcr": text(_get(row, header, spec["bill_drcr"])),
                "educational_blocked": not educational_ok(bill_date)})
    return ledgers


def build_key(files_dir: Path) -> dict:
    files = {p.name: p for p in Path(files_dir).rglob("*.xlsx")}
    key = {"rules": KEY_RULES, "files": {}}
    for name, spec in VOUCHER_FILES.items():
        key["files"][name] = {"kind": "vouchers", "vouchers": voucher_key(files[name], spec)}
    for name, spec in SALES_COLUMN_FILES.items():
        key["files"][name] = {"kind": "vouchers", "vouchers": sales_columns_key(files[name], spec)}
    for name, spec in LEDGER_FILES.items():
        key["files"][name] = {"kind": "ledgers", "ledgers": ledger_key(files[name], spec)}
    return key


def main(argv: list[str]) -> int:
    files_dir, out_dir = Path(argv[0]), Path(argv[1])
    key = build_key(files_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "expected.json").write_text(json.dumps(key, indent=2, ensure_ascii=False), encoding="utf-8")
    for name, f in key["files"].items():
        if f["kind"] == "vouchers":
            blocked = sum(v["educational_blocked"] for v in f["vouchers"])
            print(f"{name}: {len(f['vouchers'])} vouchers ({blocked} blocked by educational mode)")
        else:
            print(f"{name}: {len(f['ledgers'])} ledgers")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
