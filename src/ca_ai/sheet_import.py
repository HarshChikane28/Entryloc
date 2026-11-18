"""Agent v1: put a spreadsheet in one of Tally's common import layouts into TallyPrime.

The layout is worked out from the header row only, with no code for any one file: which columns hold
names, groups, dates, voucher types, amounts, bank details and so on. Code builds the Tally XML, and Tally
checks every entry as it imports it. Where a file leaves a judgement open (the group of a ledger it doesn't
describe, a voucher type it doesn't give), rules decide; a local model can be plugged in as the judge.
In educational mode, entries on dates Tally refuses are left out and reported, never forced in.
"""
from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from pathlib import Path
from typing import Protocol

from .guards import ledger_conflict, remember_voucher, voucher_clash

LEDGER_ROLES = {
    "name": ["name", "ledger name", "customer name", "party name", "supplier name", "account name"],
    "group": ["group name", "group", "under", "parent group", "parent"],
    "opening_balance": ["ledger - opening balance", "ledger opening balance", "opening balance"],
    "opening_drcr": ["ledger opening balance - dr/cr", "opening balance - dr/cr", "opening balance dr/cr"],
    "bill_date": ["bill - date", "bill date"],
    "bill_name": ["bill - name", "bill name", "bill no.", "bill no", "bill ref"],
    "bill_amount": ["bill - amount", "bill amount"],
    "bill_drcr": ["bill amount - dr/cr", "bill - dr/cr", "bill dr/cr"],
    "address": ["address", "address line"],
    "state": ["state", "state name"],
    "country": ["country"],
    "pincode": ["pincode", "pin code"],
    "pan": ["pan/it no.", "pan", "pan no.", "pan no", "income tax number"],
    "gstin": ["gstin", "gstin/uin", "gst no", "gst number"],
    "gst_registration_type": ["registeration type", "registration type", "gst registration type"],
    "alias": ["alias"],
    "bank_holder": ["bank account details - a/c holder's name", "a/c holder's name", "account holder name"],
    "bank_account": ["bank account details - a/c no.", "bank details - a/c no.", "a/c no.", "account number"],
    "bank_ifsc": ["bank account details - ifs code", "bank details - ifs code", "ifs code", "ifsc", "ifsc code"],
    "bank_name": ["bank account details - bank name", "bank details - bank name", "bank name"],
    "bank_branch": ["bank account details - branch", "branch"],
    "bank_ref": ["bank details - ref id", "ref id"],
    "bank_txn_type": ["bank details - transaction type", "transaction type"],
}
VOUCHER_ROLES = {
    "date": ["voucher date", "vch date", "date", "invoice date"],
    "vtype": ["voucher type name", "voucher type", "vch type"],
    "number": ["voucher number", "vch no.", "vch no", "num", "invoice number", "invoice no.", "voucher no."],
    "ledger": ["ledger name", "ledger"],
    "amount": ["ledger amount", "ledger amt", "amount"],
    "drcr": ["ledger amount dr/cr", "drcr", "dr/cr"],
    "dr": ["dr", "debit"],
    "cr": ["cr", "credit"],
    "txn_type": ["transaction type"],
    "inst_no": ["inst no.", "instrument number", "instrument no.", "cheque no."],
    "inst_date": ["inst date", "instrument date"],
    "favouring": ["favouring name"],
    "remarks": ["remarks"],
    "cross_using": ["cross using"],
    "account_number": ["a/c no.", "account number"],
    "bank_name": ["bank name"],
    "ifsc": ["ifs code", "ifsc"],
    "party": ["party name", "customer name"],
    "total": ["invoice value", "invoice amount", "invoice amt", "invoice total"],
    "sales_amount": ["sales amount", "taxable value"],
}
TAX_HEADER = re.compile(r"\b(sgst|cgst|igst|utgst|cess)\b", re.I)
CASH_BANK_GROUPS = {"cash-in-hand", "bank accounts", "bank od a/c", "bank occ a/c"}
TAX_WORDS = re.compile(r"\b(cgst|sgst|igst|utgst|gst|cess|tds|tcs|tax)\b", re.I)
EXPENSE_WORDS = re.compile(r"\b(salary|salaries|wages|rent|fees|expense|expenses|charges|petrol|fuel|travel|"
                           r"travelling|interest|shipping|discount|packaging|telephone|electricity|credit card|"
                           r"commission|insurance|repairs|freight)\b", re.I)


def norm(text: object) -> str:
    return " ".join(str(text if text is not None else "").replace("\xa0", " ").split()).casefold()


def money(value: object) -> Decimal | None:
    if value in (None, ""):
        return None
    try:
        raw = Decimal(repr(value)) if isinstance(value, float) else Decimal(str(value).replace(",", "").strip())
    except InvalidOperation:
        return None
    return raw.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def as_text(value: object) -> str:
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    if isinstance(value, datetime):
        return value.date().isoformat()
    return " ".join(str(value if value is not None else "").replace("\xa0", " ").split())


def as_date(value: object) -> date | None:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    text = as_text(value)
    for fmt in ("%Y-%m-%d", "%d-%m-%Y", "%d/%m/%Y", "%d-%b-%Y", "%d %b %Y"):
        try:
            return datetime.strptime(text, fmt).date()
        except ValueError:
            continue
    return None


def educational_ok(d: date) -> bool:
    """TallyPrime educational mode takes entries dated the 1st, 2nd or 31st only (it refused 30 April, 2026-11-07)."""
    return d.day in (1, 2, 31)


def find_roles(header: list[str], roles: dict[str, list[str]]) -> dict[str, int]:
    """Map roles to columns: exact header matches first, then longer synonyms inside a header."""
    names = [norm(h) for h in header]
    found: dict[str, int] = {}
    used: set[int] = set()
    for exact in (True, False):
        for role, synonyms in roles.items():
            if role in found:
                continue
            for syn in synonyms:
                if not exact and len(syn) < 5:
                    continue
                hit = next((i for i, h in enumerate(names) if i not in used and h
                            and (h == syn if exact else re.search(rf"(^|\W){re.escape(syn)}($|\W)", h))), None)
                if hit is not None:
                    found[role] = hit
                    used.add(hit)
                    break
    return found


class Judge(Protocol):
    def group_for(self, ledger: str, hint: str | None) -> str: ...


class RuleJudge:
    """Judgement calls by rules. A model-backed judge can replace it (the calls are the same)."""

    name = "rules"

    def group_for(self, ledger: str, hint: str | None) -> str:
        n = norm(ledger)
        if n in ("cash", "petty cash"):
            return "Cash-in-Hand"
        if re.search(r"\bbank\b", n):
            return "Bank Accounts"
        if TAX_WORDS.search(n):
            return "Duties & Taxes"
        if re.search(r"\bsales?\b", n):
            return "Sales Accounts"
        if re.search(r"\bpurchases?\b", n):
            return "Purchase Accounts"
        if EXPENSE_WORDS.search(n):
            return "Indirect Expenses"
        return hint or "Suspense A/c"


@dataclass
class LedgerRec:
    name: str
    group: str = ""
    opening: tuple[Decimal, str] | None = None
    bills: list[dict] = field(default_factory=list)
    addresses: list[str] = field(default_factory=list)
    aliases: list[str] = field(default_factory=list)
    fields: dict[str, str] = field(default_factory=dict)  # state, country, pincode, pan, gstin, bank details


@dataclass
class VoucherRec:
    date: date
    vtype: str
    number: str
    entries: list[dict] = field(default_factory=list)  # {"ledger", "amount": Decimal, "drcr", "bank": {...}?}


@dataclass
class ImportReport:
    file: str
    kind: str = "unknown"
    columns: dict[str, str] = field(default_factory=dict)
    ledgers_created: list[str] = field(default_factory=list)
    ledgers_failed: list[str] = field(default_factory=list)
    vouchers_created: list[str] = field(default_factory=list)
    vouchers_failed: list[str] = field(default_factory=list)
    skipped_educational: list[str] = field(default_factory=list)
    flags: list[str] = field(default_factory=list)  # held for the CA: would have changed what's in the books
    notes: list[str] = field(default_factory=list)
    requests: list[dict] = field(default_factory=list)

    def summary(self) -> str:
        bits = [f"read as {self.kind}"]
        if self.ledgers_created or self.ledgers_failed:
            bits.append(f"{len(self.ledgers_created)} ledgers created" +
                        (f", {len(self.ledgers_failed)} failed" if self.ledgers_failed else ""))
        if self.vouchers_created or self.vouchers_failed:
            bits.append(f"{len(self.vouchers_created)} vouchers created" +
                        (f", {len(self.vouchers_failed)} failed" if self.vouchers_failed else ""))
        if self.skipped_educational:
            bits.append(f"{len(self.skipped_educational)} left out for educational mode")
        if self.flags:
            bits.append(f"{len(self.flags)} held for the CA")
        return "; ".join(bits)


def read_sheet(path: Path) -> tuple[list[str], list[list]]:
    import openpyxl

    wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
    ws = next(s for s in wb.worksheets if "read me" not in s.title.lower())
    rows = [list(r) for r in ws.iter_rows(values_only=True) if any(c not in (None, "") for c in r)]
    wb.close()
    return [as_text(c) for c in rows[0]], rows[1:]


def _cell(row: list, cols: dict[str, int], role: str):
    i = cols.get(role)
    return row[i] if i is not None and i < len(row) else None


# ---------------------------------------------------------------- reading the layouts

def parse_ledgers(header: list[str], rows: list[list], cols: dict[str, int], judge: Judge,
                  report: ImportReport) -> list[LedgerRec]:
    default_group = None
    if "group" not in cols:
        name_header = norm(header[cols["name"]])
        default_group = ("Sundry Debtors" if "customer" in name_header else
                         "Sundry Creditors" if re.search(r"supplier|vendor", name_header) else None)
        report.notes.append(f"no group column; using {default_group or 'a judgement per ledger'}")
    ledgers: list[LedgerRec] = []
    for row in rows:
        name = as_text(_cell(row, cols, "name"))
        if name:
            group = as_text(_cell(row, cols, "group")) or default_group or judge.group_for(name, None)
            ledgers.append(LedgerRec(name=name, group=group))
        if not ledgers:
            continue
        led = ledgers[-1]
        ob = money(_cell(row, cols, "opening_balance"))
        if ob is not None and led.opening is None:
            led.opening = (abs(ob), as_text(_cell(row, cols, "opening_drcr")) or ("Dr" if ob >= 0 else "Cr"))
        bill_name = as_text(_cell(row, cols, "bill_name"))
        if bill_name:
            led.bills.append({"date": as_date(_cell(row, cols, "bill_date")), "name": bill_name,
                              "amount": money(_cell(row, cols, "bill_amount")) or Decimal("0.00"),
                              "drcr": as_text(_cell(row, cols, "bill_drcr")) or "Dr"})
        for role, target in (("address", led.addresses), ("alias", led.aliases)):
            value = as_text(_cell(row, cols, role))
            if value:
                target.append(value)
        for role in ("state", "country", "pincode", "pan", "gstin", "gst_registration_type", "bank_holder",
                     "bank_account", "bank_ifsc", "bank_name", "bank_branch", "bank_ref", "bank_txn_type"):
            value = as_text(_cell(row, cols, role))
            if value and role not in led.fields:
                led.fields[role] = value
    return ledgers


def parse_voucher_rows(rows: list[list], cols: dict[str, int], report: ImportReport) -> list[VoucherRec]:
    vouchers: list[VoucherRec] = []
    for row in rows:
        when = as_date(_cell(row, cols, "date"))
        if when is not None:
            vouchers.append(VoucherRec(date=when, vtype=as_text(_cell(row, cols, "vtype")),
                                       number=as_text(_cell(row, cols, "number"))))
        if not vouchers:
            continue
        ledger = as_text(_cell(row, cols, "ledger"))
        if not ledger:
            continue
        if "drcr" in cols:
            amount, side = money(_cell(row, cols, "amount")), as_text(_cell(row, cols, "drcr")).title()[:2]
        elif "dr" in cols or "cr" in cols:
            dr, cr = money(_cell(row, cols, "dr")), money(_cell(row, cols, "cr"))
            amount, side = (dr, "Dr") if dr not in (None, Decimal("0.00")) else (cr, "Cr")
        else:  # one signed column: Tally's Excel template writes a credit as negative
            raw = money(_cell(row, cols, "amount"))
            amount, side = (abs(raw), "Cr" if raw < 0 else "Dr") if raw is not None else (None, "Dr")
            if "signed amounts" not in " ".join(report.notes):
                report.notes.append("signed amounts: negative read as Cr (Tally's Excel template convention)")
        if amount is None:
            report.notes.append(f"no amount for {ledger} in voucher {vouchers[-1].number}")
            continue
        entry = {"ledger": ledger, "amount": abs(amount), "drcr": side}
        if as_text(_cell(row, cols, "txn_type")):
            entry["bank"] = {k: _cell(row, cols, k) for k in ("txn_type", "inst_no", "inst_date", "favouring", "remarks",
                                                             "cross_using", "account_number", "bank_name", "ifsc")}
        vouchers[-1].entries.append(entry)
    return vouchers


def parse_sales_columns(header: list[str], rows: list[list], cols: dict[str, int]) -> list[VoucherRec]:
    tax_cols = [(i, as_text(h)) for i, h in enumerate(header) if TAX_HEADER.search(h) and i not in cols.values()]
    vouchers = []
    for row in rows:
        when = as_date(_cell(row, cols, "date"))
        if when is None:
            continue
        v = VoucherRec(date=when, vtype=as_text(_cell(row, cols, "vtype")) or "Sales",
                       number=as_text(_cell(row, cols, "number")))
        v.entries.append({"ledger": as_text(_cell(row, cols, "party")), "amount": money(_cell(row, cols, "total")), "drcr": "Dr"})
        v.entries.append({"ledger": "Sales", "amount": money(_cell(row, cols, "sales_amount")), "drcr": "Cr"})
        for i, name in tax_cols:
            amount = money(row[i] if i < len(row) else None)
            if amount:
                v.entries.append({"ledger": name, "amount": amount, "drcr": "Cr"})
        vouchers.append(v)
    return vouchers


# ---------------------------------------------------------------- Tally XML

def _sub(parent: ET.Element, tag: str, text: str | None = None, **attrs) -> ET.Element:
    el = ET.SubElement(parent, tag, attrs)
    if text is not None:
        el.text = text
    return el


def ledger_xml(led: LedgerRec, books_from: str, with_bills: bool, minimal: bool = False) -> str:
    el = ET.Element("LEDGER", {"NAME": led.name, "ACTION": "Create"})
    names = _sub(el, "NAME.LIST")
    for n in [led.name, *([] if minimal else led.aliases)]:
        _sub(names, "NAME", n)
    _sub(el, "PARENT", led.group)
    party = norm(led.group) in ("sundry debtors", "sundry creditors")
    if party:
        _sub(el, "ISBILLWISEON", "Yes")
    if led.opening:
        amount, side = led.opening
        _sub(el, "OPENINGBALANCE", f"{-amount if side == 'Dr' else amount:.2f}")
        if with_bills and led.bills and not minimal:
            for b in led.bills:
                bill = _sub(el, "BILLALLOCATIONS.LIST")
                if b["date"]:
                    _sub(bill, "BILLDATE", b["date"].strftime("%Y%m%d"))
                _sub(bill, "NAME", b["name"])
                _sub(bill, "OPENINGBALANCE", f"{-b['amount'] if b['drcr'] == 'Dr' else b['amount']:.2f}")
    if minimal:
        return ET.tostring(el, encoding="unicode")
    f = led.fields
    if f.get("pan"):
        _sub(el, "INCOMETAXNUMBER", f["pan"])
    if led.addresses or f.get("state") or f.get("country") or f.get("pincode"):
        mail = _sub(el, "LEDMAILINGDETAILS.LIST")
        if led.addresses:
            lines = _sub(mail, "ADDRESS.LIST", TYPE="String")
            for line in led.addresses:
                _sub(lines, "ADDRESS", line)
        _sub(mail, "APPLICABLEFROM", books_from)
        _sub(mail, "MAILINGNAME", led.name)
        for role, tag in (("state", "STATE"), ("country", "COUNTRY"), ("pincode", "PINCODE")):
            if f.get(role):
                _sub(mail, tag, f[role])
    if f.get("gstin") or f.get("gst_registration_type"):
        gst = _sub(el, "LEDGSTREGDETAILS.LIST")
        _sub(gst, "APPLICABLEFROM", books_from)
        if f.get("gst_registration_type"):
            _sub(gst, "GSTREGISTRATIONTYPE", f["gst_registration_type"])
        if f.get("gstin"):
            _sub(gst, "GSTIN", f["gstin"])
    bank_ledger = norm(led.group) in CASH_BANK_GROUPS - {"cash-in-hand"}
    if bank_ledger:
        for role, tag in (("bank_holder", "BANKACCHOLDERNAME"), ("bank_account", "BANKDETAILS"),
                          ("bank_ifsc", "IFSCODE"), ("bank_name", "BANKINGCONFIGBANK"), ("bank_branch", "BRANCHNAME")):
            if f.get(role):
                _sub(el, tag, f[role])
    elif f.get("bank_account") or f.get("bank_ifsc"):
        pay = _sub(el, "PAYMENTDETAILS.LIST")
        for role, tag in (("bank_ifsc", "IFSCODE"), ("bank_name", "BANKNAME"), ("bank_account", "ACCOUNTNUMBER")):
            if f.get(role):
                _sub(pay, tag, f[role])
        _sub(pay, "PAYMENTFAVOURING", led.name)
        if f.get("bank_ref"):
            _sub(pay, "TRANSACTIONNAME", f["bank_ref"])
        if f.get("bank_txn_type"):
            _sub(pay, "DEFAULTTRANSACTIONTYPE", f["bank_txn_type"])
        _sub(pay, "SETASDEFAULT", "Yes")
    return ET.tostring(el, encoding="unicode")


def voucher_xml(v: VoucherRec) -> str:
    el = ET.Element("VOUCHER", {"VCHTYPE": v.vtype, "ACTION": "Create", "OBJVIEW": "Accounting Voucher View"})
    ymd = v.date.strftime("%Y%m%d")
    _sub(el, "DATE", ymd)
    _sub(el, "VOUCHERTYPENAME", v.vtype)
    if v.number:
        _sub(el, "VOUCHERNUMBER", v.number)
    _sub(el, "PERSISTEDVIEW", "Accounting Voucher View")
    for e in v.entries:
        signed = -e["amount"] if e["drcr"] == "Dr" else e["amount"]
        entry = _sub(el, "ALLLEDGERENTRIES.LIST")
        _sub(entry, "LEDGERNAME", e["ledger"])
        _sub(entry, "ISDEEMEDPOSITIVE", "Yes" if e["drcr"] == "Dr" else "No")
        _sub(entry, "AMOUNT", f"{signed:.2f}")
        bank = e.get("bank")
        if bank:
            alloc = _sub(entry, "BANKALLOCATIONS.LIST")
            _sub(alloc, "DATE", ymd)
            inst_date = as_date(bank.get("inst_date"))
            if inst_date:
                _sub(alloc, "INSTRUMENTDATE", inst_date.strftime("%Y%m%d"))
            for key, tag in (("txn_type", "TRANSACTIONTYPE"), ("favouring", "PAYMENTFAVOURING"),
                             ("inst_no", "INSTRUMENTNUMBER"), ("cross_using", "CHEQUECROSSCOMMENT"),
                             ("account_number", "ACCOUNTNUMBER"), ("bank_name", "BANKNAME"), ("ifsc", "IFSCODE"),
                             ("remarks", "REMARKS")):
                value = as_text(bank.get(key))
                if value:
                    _sub(alloc, tag, value)
            _sub(alloc, "PAYMENTMODE", "Transacted")
            _sub(alloc, "AMOUNT", f"{signed:.2f}")
    return ET.tostring(el, encoding="unicode")


# ---------------------------------------------------------------- the agent

class SheetImportAgent:
    version = "v1 (reads Tally import layouts; rules judge)"

    def __init__(self, judge: Judge | None = None, educational_mode: bool = True):
        self.judge = judge or RuleJudge()
        self.educational_mode = educational_mode

    def _post(self, lab, report: ImportReport, kind: str, label: str, xml: str) -> bool:
        outcome, raw = lab.import_xml("All Masters" if kind == "ledger" else "Vouchers", xml)
        ok = outcome.ok and (outcome.created + outcome.altered) > 0
        report.requests.append({"kind": kind, "label": label, "xml": xml, "ok": ok,
                                "line_errors": outcome.line_errors, "created": outcome.created})
        return ok

    def _create_ledger(self, lab, report: ImportReport, led: LedgerRec, existing: dict[str, dict]) -> None:
        """existing: lab.ledger_brief(), kept up to date as ledgers are created."""
        have = existing.get(norm(led.name))
        if have and norm(led.name) not in getattr(lab, "harness_leftovers", set()):
            why = ledger_conflict(have, led.group, led.opening)
            if why:
                report.flags.append(f"ledger {led.name}: {why}; left as it is in Tally")
                return
        with_bills = bool(led.bills)
        if with_bills and self.educational_mode and any(b["date"] and not educational_ok(b["date"]) for b in led.bills):
            with_bills = False
            report.skipped_educational.append(f"opening bills of {led.name} ({len(led.bills)})")
        full = ledger_xml(led, lab.books_from, with_bills)
        if self._post(lab, report, "ledger", led.name, full):
            report.ledgers_created.append(led.name)
        elif any("exist" in e.lower() for e in report.requests[-1]["line_errors"]) and self._post(
                lab, report, "ledger", f"{led.name} (update existing)", full.replace('ACTION="Create"', 'ACTION="Alter"', 1)):
            report.ledgers_created.append(led.name)
            report.notes.append(f"{led.name}: already in the company, so its details were updated")
        elif self._post(lab, report, "ledger", f"{led.name} (minimal)", ledger_xml(led, lab.books_from, False, minimal=True)):
            report.ledgers_created.append(led.name)
            report.notes.append(f"{led.name}: created with name, group and opening balance only "
                                f"({'; '.join(report.requests[-2]['line_errors'][:1]) or 'Tally refused the full ledger'})")
        else:
            report.ledgers_failed.append(f"{led.name}: {'; '.join(report.requests[-1]['line_errors'][:1])}")
            return
        existing[norm(led.name)] = {"name": led.name, "group": led.group,
                                    "opening": f"{led.opening[0]:.2f} {led.opening[1]}" if led.opening else ""}

    def _post_vouchers(self, lab, report: ImportReport, vouchers: list[VoucherRec]) -> None:
        existing = lab.ledger_brief()
        numbers = lab.voucher_keys()
        # Ledgers the vouchers use but nobody described: judge their groups from how the vouchers use them.
        for v in vouchers:
            vt = norm(v.vtype)
            for e in v.entries:
                if norm(e["ledger"]) in existing:  # vouchers only add missing ledgers, never change one
                    continue
                hint = None
                if (vt == "receipt" and e["drcr"] == "Cr") or (vt == "sales" and e["drcr"] == "Dr"):
                    hint = "Sundry Debtors"
                elif (vt == "payment" and e["drcr"] == "Dr") or (vt == "purchase" and e["drcr"] == "Cr"):
                    hint = "Sundry Creditors"
                led = LedgerRec(name=e["ledger"], group=self.judge.group_for(e["ledger"], hint))
                self._create_ledger(lab, report, led, existing)
        groups = {k: x["group"] for k, x in existing.items()}
        for v in vouchers:
            if not v.vtype:
                v.vtype = self._voucher_type(v, groups)
                report.notes.append(f"voucher {v.number}: type worked out as {v.vtype}")
            label = f"{v.vtype} {v.number} on {v.date.isoformat()}"
            dr = sum(e["amount"] for e in v.entries if e["drcr"] == "Dr")
            cr = sum(e["amount"] for e in v.entries if e["drcr"] == "Cr")
            if dr != cr:
                report.vouchers_failed.append(f"{label}: debits {dr} and credits {cr} don't match; not posted")
                continue
            if self.educational_mode and not educational_ok(v.date):
                report.skipped_educational.append(label)
                continue
            clash = voucher_clash(numbers, v.vtype, v.number)
            if clash:
                report.flags.append(f"voucher {label}: {clash}; not posted or renumbered")
                continue
            if self._post(lab, report, "voucher", label, voucher_xml(v)):
                report.vouchers_created.append(label)
                remember_voucher(numbers, v.vtype, v.number, v.date.isoformat())
            else:
                report.vouchers_failed.append(f"{label}: {'; '.join(report.requests[-1]['line_errors'][:1])}")

    @staticmethod
    def _voucher_type(v: VoucherRec, groups: dict[str, str]) -> str:
        cash_bank = {e["ledger"] for e in v.entries if norm(groups.get(norm(e["ledger"]), "")) in CASH_BANK_GROUPS}
        if cash_bank and len(cash_bank) == len({e["ledger"] for e in v.entries}):
            return "Contra"
        if any(e["ledger"] in cash_bank and e["drcr"] == "Cr" for e in v.entries):
            return "Payment"
        if any(e["ledger"] in cash_bank and e["drcr"] == "Dr" for e in v.entries):
            return "Receipt"
        return "Journal"

    def import_file(self, path: Path, lab) -> ImportReport:
        report = ImportReport(file=path.name)
        header, rows = read_sheet(path)
        vcols = find_roles(header, VOUCHER_ROLES)
        lcols = find_roles(header, LEDGER_ROLES)
        if "ledger" in vcols and "date" in vcols:
            report.kind, cols = "vouchers in rows", vcols
            vouchers = parse_voucher_rows(rows, vcols, report)
        elif {"party", "date", "total"} <= vcols.keys():
            report.kind, cols = "sales in columns", vcols
            vouchers = parse_sales_columns(header, rows, vcols)
        elif "name" in lcols and "date" not in vcols:
            report.kind, cols = "ledger masters", lcols
            vouchers = None
        else:
            report.notes.append("couldn't tell what this layout holds")
            return report
        report.columns = {role: header[i] for role, i in cols.items()}
        if vouchers is None:
            existing = lab.ledger_brief()
            for led in parse_ledgers(header, rows, lcols, self.judge, report):
                self._create_ledger(lab, report, led, existing)
        else:
            self._post_vouchers(lab, report, vouchers)
        return report
