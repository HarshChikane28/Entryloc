"""The TallyPrime test lab for test v2: prepare, empty and read back the test company.

Every request names the company in SVCURRENTCOMPANY, so nothing here touches any other company.
The formats below are the ones TallyPrime itself returned in the 2026-11-07 probes.
"""
from __future__ import annotations

import xml.etree.ElementTree as ET
from datetime import date
from decimal import Decimal, InvalidOperation
from xml.sax.saxutils import escape, quoteattr

from ..tally import ImportOutcome, TallyClient, parse_import_response, sanitize

DEFAULT_LEDGERS = {"cash", "profit & loss a/c"}  # Tally creates these two; they can't be deleted
VOUCHER_TYPES = ("Receipt", "Payment", "Contra", "Journal", "Sales", "Purchase", "Credit Note", "Debit Note")


def tally_date(iso: str) -> str:
    """Tally's own date format, needed in voucher-delete requests: 01-Apr-2023."""
    return date.fromisoformat(iso).strftime("%d-%b-%Y")


def iso_date(yyyymmdd: str | None) -> str:
    s = (yyyymmdd or "").strip()
    return f"{s[:4]}-{s[4:6]}-{s[6:8]}" if len(s) == 8 and s.isdigit() else s


def amount_side(text: str | None) -> tuple[str, str]:
    """Tally writes a debit as a negative amount."""
    try:
        value = Decimal((text or "0").strip() or "0")
    except InvalidOperation:
        value = Decimal(0)
    return f"{abs(value):.2f}", ("Dr" if value < 0 else "Cr")


def _t(el: ET.Element | None, tag: str) -> str:
    return " ".join((el.findtext(tag) or "").split()) if el is not None else ""


def parse_ledger(el: ET.Element) -> dict:
    name = " ".join((el.get("NAME") or el.findtext("NAME") or "").split())
    names = [" ".join((n.text or "").split()) for lst in el.iter("NAME.LIST") for n in lst.findall("NAME")]
    rec: dict = {"name": name, "group": _t(el, "PARENT"),
                 "aliases": [n for n in names if n and n.casefold() != name.casefold()]}
    ob = (el.findtext("OPENINGBALANCE") or "").strip()
    if ob:
        amount, side = amount_side(ob)
        if Decimal(amount) != 0:
            rec["opening_balance"] = f"{amount} {side}"
    if _t(el, "INCOMETAXNUMBER"):
        rec["pan"] = _t(el, "INCOMETAXNUMBER")
    gst = next((g for g in el.findall("LEDGSTREGDETAILS.LIST") if _t(g, "GSTIN") or _t(g, "GSTREGISTRATIONTYPE")), None)
    rec["gstin"] = _t(gst, "GSTIN") or _t(el, "PARTYGSTIN")
    rec["gst_registration_type"] = _t(gst, "GSTREGISTRATIONTYPE") or _t(el, "GSTREGISTRATIONTYPE")
    mail = next((m for m in el.findall("LEDMAILINGDETAILS.LIST")), None)
    source = mail if mail is not None else el
    rec["addresses"] = [" ".join((a.text or "").split()) for a in source.iter("ADDRESS") if (a.text or "").strip()]
    rec["state"] = _t(mail, "STATE") or _t(el, "LEDSTATENAME")
    rec["country"] = _t(mail, "COUNTRY") or _t(el, "COUNTRYNAME")
    rec["pincode"] = _t(mail, "PINCODE") or _t(el, "PINCODE")
    rec["bank_account_holder"] = _t(el, "BANKACCHOLDERNAME")
    rec["bank_account_number"] = _t(el, "BANKDETAILS")
    rec["bank_ifsc"] = _t(el, "IFSCODE")
    rec["bank_name"] = _t(el, "BANKINGCONFIGBANK")
    rec["bank_branch"] = _t(el, "BRANCHNAME")
    pay = next((p for p in el.findall("PAYMENTDETAILS.LIST") if _t(p, "ACCOUNTNUMBER") or _t(p, "IFSCODE")), None)
    rec["party_bank_ref"] = _t(pay, "TRANSACTIONNAME")
    rec["party_bank_transaction_type"] = _t(pay, "DEFAULTTRANSACTIONTYPE")
    rec["party_bank_account_number"] = _t(pay, "ACCOUNTNUMBER")
    rec["party_bank_ifsc"] = _t(pay, "IFSCODE")
    rec["party_bank_name"] = _t(pay, "BANKNAME")
    rec["bills"] = []
    for b in el.findall("BILLALLOCATIONS.LIST"):
        if _t(b, "NAME"):
            amount, side = amount_side(b.findtext("OPENINGBALANCE"))
            rec["bills"].append({"date": iso_date(_t(b, "BILLDATE")), "name": _t(b, "NAME"), "amount": amount, "drcr": side})
    return rec


def parse_voucher(el: ET.Element) -> dict:
    entries, allocations = [], []
    for tag in ("ALLLEDGERENTRIES.LIST", "LEDGERENTRIES.LIST"):
        for e in el.findall(tag):
            ledger = _t(e, "LEDGERNAME")
            if not ledger:
                continue
            amount, side = amount_side(e.findtext("AMOUNT"))
            entries.append({"ledger": ledger, "amount": amount, "drcr": side})
            for b in e.findall("BANKALLOCATIONS.LIST"):
                if not any((x.text or "").strip() for x in b.iter() if x is not b and len(x) == 0):
                    continue  # Tally writes an empty allocation block on every line; keep only real ones
                allocations.append({
                    "ledger": ledger, "transaction_type": _t(b, "TRANSACTIONTYPE"),
                    "instrument_number": _t(b, "INSTRUMENTNUMBER"), "instrument_date": iso_date(_t(b, "INSTRUMENTDATE")),
                    "favouring_name": _t(b, "PAYMENTFAVOURING"), "remarks": _t(b, "REMARKS") or _t(el, "REMARKS"),
                    "cross_using": _t(b, "CHEQUECROSSCOMMENT"), "account_number": _t(b, "ACCOUNTNUMBER"),
                    "bank_name": _t(b, "BANKNAME"), "ifsc": _t(b, "IFSCODE")})
        if entries:
            break
    return {"date": iso_date(_t(el, "DATE")), "vtype": _t(el, "VOUCHERTYPENAME"), "number": _t(el, "VOUCHERNUMBER"),
            "entries": entries, "bank_allocations": allocations}


class TallyLab:
    def __init__(self, client: TallyClient, company: str, books_from: str = "20230401", to_date: str = "20250331"):
        self.harness_leftovers: set[str] = set()  # casefolded names reset() couldn't delete; agents may update them
        self.client = client
        self.company = company
        self.books_from = books_from
        self.to_date = to_date

    # ---- plumbing
    def _statics(self, period: bool = True) -> str:
        dates = f"<SVFROMDATE>{self.books_from}</SVFROMDATE><SVTODATE>{self.to_date}</SVTODATE>" if period else ""
        return (f"<SVCURRENTCOMPANY>{escape(self.company)}</SVCURRENTCOMPANY>{dates}"
                "<SVEXPORTFORMAT>$$SysName:XML</SVEXPORTFORMAT>")

    def collection(self, ctype: str, fetch: str | None = None) -> ET.Element:
        # Masters are read without a date period: an all-fields ledger export over a period froze TallyPrime
        # twice on 2026-11-07, while the same export without one worked in the probes.
        what = f"<FETCH>{fetch}</FETCH>" if fetch else "<NATIVEMETHOD>*</NATIVEMETHOD>"
        statics = self._statics(period=(ctype == "Voucher"))
        xml = ("<ENVELOPE><HEADER><VERSION>1</VERSION><TALLYREQUEST>Export</TALLYREQUEST><TYPE>Collection</TYPE>"
               f"<ID>CaAiLab</ID></HEADER><BODY><DESC><STATICVARIABLES>{statics}</STATICVARIABLES><TDL><TDLMESSAGE>"
               f"<COLLECTION NAME=\"CaAiLab\" ISMODIFY=\"No\"><TYPE>{ctype}</TYPE>{what}</COLLECTION>"
               "</TDLMESSAGE></TDL></DESC></BODY></ENVELOPE>")
        return ET.fromstring(sanitize(self.client.send(xml)))

    def register(self, voucher_type: str) -> ET.Element:
        xml = ("<ENVELOPE><HEADER><TALLYREQUEST>Export Data</TALLYREQUEST></HEADER><BODY><EXPORTDATA><REQUESTDESC>"
               "<REPORTNAME>Voucher Register</REPORTNAME><STATICVARIABLES>"
               f"{self._statics()}<VOUCHERTYPENAME>{escape(voucher_type)}</VOUCHERTYPENAME></STATICVARIABLES>"
               "</REQUESTDESC></EXPORTDATA></BODY></ENVELOPE>")
        return ET.fromstring(sanitize(self.client.send(xml)))

    def import_xml(self, report: str, body: str) -> tuple[ImportOutcome, str]:
        """report: 'All Masters' or 'Vouchers'. Returns the parsed outcome and Tally's raw answer."""
        xml = ("<ENVELOPE><HEADER><TALLYREQUEST>Import Data</TALLYREQUEST></HEADER><BODY><IMPORTDATA><REQUESTDESC>"
               f"<REPORTNAME>{report}</REPORTNAME><STATICVARIABLES><SVCURRENTCOMPANY>{escape(self.company)}"
               "</SVCURRENTCOMPANY></STATICVARIABLES></REQUESTDESC><REQUESTDATA>"
               f"<TALLYMESSAGE>{body}</TALLYMESSAGE></REQUESTDATA></IMPORTDATA></BODY></ENVELOPE>")
        raw = self.client.send(xml)
        return parse_import_response(raw), raw

    # ---- state
    def loaded_companies(self) -> dict[str, str]:
        """Companies open in Tally, with their books-from date. Asks without naming a company."""
        xml = ("<ENVELOPE><HEADER><VERSION>1</VERSION><TALLYREQUEST>Export</TALLYREQUEST><TYPE>Collection</TYPE>"
               "<ID>CaAiCompanies</ID></HEADER><BODY><DESC><STATICVARIABLES><SVEXPORTFORMAT>$$SysName:XML"
               "</SVEXPORTFORMAT></STATICVARIABLES><TDL><TDLMESSAGE><COLLECTION NAME=\"CaAiCompanies\" ISMODIFY=\"No\">"
               "<TYPE>Company</TYPE><FETCH>NAME, BOOKSFROM</FETCH></COLLECTION></TDLMESSAGE></TDL></DESC></BODY></ENVELOPE>")
        root = ET.fromstring(sanitize(self.client.send(xml)))
        return {" ".join((c.get("NAME") or "").split()): _t(c, "BOOKSFROM") for c in root.iter("COMPANY") if c.get("NAME")}

    def require_company(self) -> None:
        """Stop unless the test company is open with the expected books-from date (requests for a company that
        isn't loaded seemed to crash TallyPrime on 2026-11-07)."""
        companies = self.loaded_companies()
        if self.company not in companies:
            raise RuntimeError(f"{self.company!r} isn't open in TallyPrime (open: {sorted(companies) or 'none'})")
        if companies[self.company] and companies[self.company] != self.books_from:
            raise RuntimeError(f"{self.company!r} books begin {companies[self.company]}, expected {self.books_from}")

    def ledger_names(self) -> list[str]:
        root = self.collection("Ledger", "NAME, PARENT")
        return [" ".join((el.get("NAME") or "").split()) for el in root.iter("LEDGER") if el.get("NAME")]

    def ledger_groups(self) -> dict[str, str]:
        root = self.collection("Ledger", "NAME, PARENT")
        return {" ".join((el.get("NAME") or "").split()).casefold(): _t(el, "PARENT")
                for el in root.iter("LEDGER") if el.get("NAME")}

    def group_names(self) -> list[str]:
        root = self.collection("Group", "NAME")
        return [" ".join((el.get("NAME") or "").split()) for el in root.iter("GROUP") if el.get("NAME")]

    def ledger_brief(self) -> dict[str, dict]:
        """Each ledger's name, group and opening balance ('15000.00 Cr'), keyed by casefolded name."""
        root = self.collection("Ledger", "NAME, PARENT, OPENINGBALANCE")
        out = {}
        for el in root.iter("LEDGER"):
            name = " ".join((el.get("NAME") or "").split())
            if not name:
                continue
            ob = (el.findtext("OPENINGBALANCE") or "").strip()
            amount, side = amount_side(ob) if ob else ("0.00", "Dr")
            out[name.casefold()] = {"name": name, "group": _t(el, "PARENT"),
                                    "opening": "" if Decimal(amount) == 0 else f"{amount} {side}"}
        return out

    def voucher_keys(self) -> dict[tuple[str, str], str]:
        """{(type, number) casefolded: date} for every voucher, for the repeated-number guard."""
        out = {}
        for v in self.vouchers():
            if v["number"]:
                out[(" ".join(v["vtype"].split()).casefold(), " ".join(v["number"].split()).casefold())] = v["date"]
        return out

    def vouchers(self) -> list[dict]:
        """Every voucher, through each type's Voucher Register: a voucher collection only sees the company's
        current financial year (it missed May 2024 vouchers on 2026-11-07), while the register honours the period."""
        out = []
        for vt in VOUCHER_TYPES:
            for el in self.register(vt).iter("VOUCHER"):
                vtype = _t(el, "VOUCHERTYPENAME")
                if vtype:
                    out.append({"date": iso_date(_t(el, "DATE")), "vtype": vtype, "number": _t(el, "VOUCHERNUMBER"),
                                "masterid": _t(el, "MASTERID")})
        return out

    # ---- set-up and reset
    def use_manual_numbering(self, voucher_types=VOUCHER_TYPES) -> list[str]:
        """Keep the file's voucher numbers: Tally's default numbering series is automatic and overrides them."""
        problems = []
        for vt in voucher_types:
            body = (f"<VOUCHERTYPE NAME={quoteattr(vt)} ACTION=\"Alter\"><VOUCHERNUMBERSERIES.LIST><NAME>Default</NAME>"
                    "<NUMBERINGMETHOD>Manual</NUMBERINGMETHOD></VOUCHERNUMBERSERIES.LIST></VOUCHERTYPE>")
            outcome, _ = self.import_xml("All Masters", body)
            if not outcome.ok:
                problems.append(f"{vt}: {outcome.line_errors or outcome.as_dict()}")
        return problems

    def reset(self) -> dict:
        """Delete every voucher and every ledger except Tally's own Cash and Profit & Loss A/c."""
        deleted_v = deleted_l = 0
        for v in self.vouchers():
            body = (f"<VOUCHER DATE=\"{tally_date(v['date'])}\" TAGNAME=\"MasterID\" TAGVALUE=\"{v['masterid']}\" "
                    f"VCHTYPE={quoteattr(v['vtype'])} ACTION=\"Delete\"></VOUCHER>")
            deleted_v += self.import_xml("Vouchers", body)[0].deleted
        for name in self.ledger_names():
            if name.casefold() in DEFAULT_LEDGERS:
                continue
            body = (f"<LEDGER NAME={quoteattr(name)} ACTION=\"Delete\"><NAME.LIST><NAME>{escape(name)}</NAME>"
                    "</NAME.LIST></LEDGER>")
            deleted_l += self.import_xml("All Masters", body)[0].deleted
        left_v = self.vouchers()
        left_l = [n for n in self.ledger_names() if n.casefold() not in DEFAULT_LEDGERS]
        self.harness_leftovers = {n.casefold() for n in left_l}
        if left_v:
            raise RuntimeError(f"the test company still has {len(left_v)} vouchers after the reset")
        # Ledgers held by a voucher Tally refused but kept out of sight can't be removed (seen 2026-11-07):
        # report them instead of stopping. The agent then updates them like any existing ledger.
        return {"vouchers_deleted": deleted_v, "ledgers_deleted": deleted_l, "ledgers_left": left_l}

    # ---- read back
    LEDGER_FETCH = ("NAME, PARENT, OPENINGBALANCE, INCOMETAXNUMBER, PARTYGSTIN, GSTREGISTRATIONTYPE, BANKACCHOLDERNAME, "
                    "BANKDETAILS, IFSCODE, BANKINGCONFIGBANK, BRANCHNAME, LANGUAGENAME, LEDGSTREGDETAILS, "
                    "LEDMAILINGDETAILS, PAYMENTDETAILS, BILLALLOCATIONS")

    def snapshot(self) -> dict:
        # Named fields only: an all-fields (NATIVEMETHOD *) ledger export is a suspect in the 2026-11-07 crashes.
        ledgers = {}
        for el in self.collection("Ledger", self.LEDGER_FETCH).iter("LEDGER"):
            if el.get("NAME"):
                rec = parse_ledger(el)
                ledgers[rec["name"].casefold()] = rec
        vouchers = []
        for vt in VOUCHER_TYPES:
            vouchers += [parse_voucher(el) for el in self.register(vt).iter("VOUCHER") if _t(el, "VOUCHERTYPENAME")]
        return {"ledgers": ledgers, "vouchers": vouchers}
