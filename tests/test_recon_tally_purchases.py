"""The Tally purchase register, read-only, on recorded-style answers through a fake transport (nothing touches TallyPrime)."""
from __future__ import annotations

import re
from datetime import date
from decimal import Decimal

import pytest

from ca_ai.journals.sources.guards import ReadOnlyTally, ReadOnlyViolation
from ca_ai.recon.gst_match import match
from ca_ai.recon.tally_purchases import read_purchases

LEDGERS = """<ENVELOPE><LEDGER NAME="Eastgate Supplies"><PARENT>Sundry Creditors</PARENT><PARTYGSTIN>27AABCE1111F1ZD</PARTYGSTIN></LEDGER>
<LEDGER NAME="Input CGST"><PARENT>Duties &amp; Taxes</PARENT><GSTDUTYHEAD>Central Tax</GSTDUTYHEAD></LEDGER>
<LEDGER NAME="Input SGST"><PARENT>Duties &amp; Taxes</PARENT><GSTDUTYHEAD>State Tax</GSTDUTYHEAD></LEDGER>
<LEDGER NAME="Purchases"><PARENT>Purchase Accounts</PARENT></LEDGER><LEDGER NAME="Round Off"><PARENT>Indirect Expenses</PARENT></LEDGER></ENVELOPE>"""
VTYPES = """<ENVELOPE><VOUCHERTYPE NAME="Purchase"><PARENT></PARENT></VOUCHERTYPE><VOUCHERTYPE NAME="Debit Note"><PARENT></PARENT></VOUCHERTYPE>
<VOUCHERTYPE NAME="Bulk Purchase"><PARENT>Purchase</PARENT></VOUCHERTYPE><VOUCHERTYPE NAME="Purchase Order"><PARENT></PARENT></VOUCHERTYPE>
<VOUCHERTYPE NAME="Journal"><PARENT></PARENT></VOUCHERTYPE></ENVELOPE>"""


def voucher(vtype, number, d, party, lines, ref="ES/1", cancelled="No", mid="1", ref_date="20260302"):
    ents = "".join(f"<ALLLEDGERENTRIES.LIST><LEDGERNAME>{n}</LEDGERNAME><AMOUNT>{a}</AMOUNT></ALLLEDGERENTRIES.LIST>" for n, a in lines)
    return (f"<VOUCHER><VOUCHERTYPENAME>{vtype}</VOUCHERTYPENAME><VOUCHERNUMBER>{number}</VOUCHERNUMBER><DATE>{d}</DATE>"
            f"<PARTYLEDGERNAME>{party}</PARTYLEDGERNAME><REFERENCE>{ref}</REFERENCE><REFERENCEDATE>{ref_date}</REFERENCEDATE>"
            f"<ISCANCELLED>{cancelled}</ISCANCELLED><MASTERID>{mid}</MASTERID>{ents}</VOUCHER>")


class FakeTally:
    def __init__(self, daybook: dict[str, str]):
        self.daybook, self.sent = daybook, []

    def send(self, xml):
        self.sent.append(xml)
        if "CaAiRcLedgers" in xml:
            return LEDGERS
        if "CaAiRcVchTypes" in xml:
            return VTYPES
        m = re.search(r"<SVFROMDATE>(\d{6})", xml)
        return f"<ENVELOPE>{self.daybook.get(m.group(1), '')}</ENVELOPE>"

    def is_running(self):
        return True

    def loaded_companies(self):
        return {}


PUR = voucher("Purchase", "P-1", "20260303", "Eastgate Supplies", [("Eastgate Supplies", "11800.00"), ("Purchases", "-10000.00"),
                                                                     ("Input CGST", "-900.00"), ("Input SGST", "-900.00")])
DN = voucher("Debit Note", "DN-1", "20260310", "Eastgate Supplies", [("Eastgate Supplies", "-1180.00"), ("Purchases", "1000.00"),
                                                                       ("Input CGST", "90.00"), ("Input SGST", "90.00")], ref="CN-7", mid="2")


def read(daybook):
    t = FakeTally(daybook)
    return read_purchases(ReadOnlyTally(t), "Riverside Components Pvt Ltd", date(2026, 3, 1), date(2026, 3, 31)), t


def test_purchase_and_debit_note():
    r, _ = read({"202603": PUR + DN})
    p, d = r.docs
    assert (p.doc_type, p.number, p.supplier_gstin, p.taxable, p.cgst, p.sgst, p.value) == (
        "INV", "ES/1", "27AABCE1111F1ZD", Decimal("10000.00"), Decimal("900.00"), Decimal("900.00"), Decimal("11800.00"))
    assert (d.doc_type, d.number, d.taxable, d.cgst, d.value) == ("CRN", "CN-7", Decimal("1000.00"), Decimal("90.00"), Decimal("1180.00"))
    assert p.voucher_no == "P-1" and p.voucher_date == date(2026, 3, 3) and p.date == date(2026, 3, 2)


def test_derived_voucher_types_count_and_other_types_do_not():
    other = voucher("Purchase Order", "PO-1", "20260303", "Eastgate Supplies", [("Purchases", "-5.00")], mid="3")
    journal = voucher("Journal", "J-1", "20260303", "", [("Purchases", "-5.00"), ("Round Off", "5.00")], mid="4")
    bulk = voucher("Bulk Purchase", "B-1", "20260304", "Eastgate Supplies", [("Eastgate Supplies", "118.00"), ("Purchases", "-100.00"),
                                                                              ("Input CGST", "-9.00"), ("Input SGST", "-9.00")], ref="B/1", mid="5")
    r, _ = read({"202603": other + journal + bulk})
    assert [d.number for d in r.docs] == ["B/1"]


def test_cancelled_vouchers_are_left_out_and_round_off_is_not_taxable():
    cancelled = voucher("Purchase", "P-2", "20260305", "Eastgate Supplies", [("Eastgate Supplies", "118.00")], cancelled="Yes", mid="6")
    rounded = voucher("Purchase", "P-3", "20260306", "Eastgate Supplies", [("Eastgate Supplies", "118.30"), ("Purchases", "-100.00"),
                                                                           ("Input CGST", "-9.00"), ("Input SGST", "-9.00"), ("Round Off", "-0.30")],
                      ref="R/1", mid="7")
    r, _ = read({"202603": cancelled + rounded})
    assert [d.number for d in r.docs] == ["R/1"] and r.docs[0].taxable == Decimal("100.00")


def test_missing_reference_is_flagged_and_unreadable_amount_is_rejected():
    noref = voucher("Purchase", "P-4", "20260305", "Eastgate Supplies", [("Eastgate Supplies", "118.00"), ("Purchases", "-100.00")], ref="", mid="8")
    bad = voucher("Purchase", "P-5", "20260305", "Eastgate Supplies", [("Eastgate Supplies", "x"), ("Purchases", "-100.00")], mid="9")
    r, _ = read({"202603": noref + bad})
    assert len(r.docs) == 1 and "no_supplier_invoice_number" in r.docs[0].flags and r.docs[0].number == "P-4"
    assert r.rejected_total == 1 and "P-5" in r.rejected[0]


def test_it_matches_a_2b_document_end_to_end():
    from ca_ai.recon.gst_match import GstDoc
    r, _ = read({"202603": PUR})
    t = GstDoc("2b", "x", "27AABCE1111F1ZD", "Eastgate", "INV", "ES/1", date(2026, 3, 2), Decimal("10000"), Decimal(0), Decimal(900),
               Decimal(900), Decimal(0), Decimal("11800"))
    assert [i.bucket for i in match(r.docs, [t])] == ["MATCHED"]


def test_only_export_requests_are_sent_and_no_balance_or_period_on_masters():
    _, t = read({"202603": PUR})
    assert t.sent and all("<TALLYREQUEST>Export" in x for x in t.sent)
    masters = [x for x in t.sent if "CaAiRc" in x]
    assert masters and all("SVFROMDATE" not in x and "BALANCE" not in x.upper() for x in masters)
    assert not any("IMPORT" in x.upper() for x in t.sent)


def test_a_write_request_is_refused_by_the_guard():
    with pytest.raises(ReadOnlyViolation):
        ReadOnlyTally(FakeTally({})).send("<ENVELOPE><HEADER><TALLYREQUEST>Import Data</TALLYREQUEST></HEADER></ENVELOPE>")
