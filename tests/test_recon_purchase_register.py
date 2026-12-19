"""Reading an uploaded purchase register."""
from __future__ import annotations

from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest

from ca_ai.journals.model import JournalFileError
from ca_ai.recon.purchase_register import read_register

SAMPLES = Path(__file__).resolve().parents[1] / "src" / "ca_ai" / "samples" / "reconciliation"
HEAD = "Voucher No,Voucher Date,Supplier GSTIN,Supplier Name,Supplier Invoice No,Supplier Invoice Date,Taxable Value,IGST,CGST,SGST,Invoice Value\n"


def csv(*rows: str, head: str = HEAD) -> bytes:
    return (head + "\n".join(rows) + "\n").encode()


def test_the_sample_register_reads_as_csv_and_xlsx_alike():
    a = read_register((SAMPLES / "riverside_purchase_register_032026_SYNTHETIC.csv").read_bytes(), "r.csv")
    b = read_register((SAMPLES / "riverside_purchase_register_032026_SYNTHETIC.xlsx").read_bytes(), "r.xlsx")
    assert len(a.docs) == len(b.docs) == 13
    key = lambda r: sorted((d.supplier_gstin, d.doc_type, d.number, str(d.date), str(d.taxable), str(d.igst)) for d in r.docs)  # noqa: E731
    assert key(a) == key(b)
    assert {d.doc_type for d in a.docs} == {"INV", "CRN"}


def test_basic_row_and_synonyms():
    r = read_register(csv("PUR-1,2026-03-03,27AABCE1111F1ZD,Eastgate,ES/1,2026-03-02,1000.00,0,90,90,1180"), "r.csv")
    d = r.docs[0]
    assert (d.voucher_no, d.number, d.date, d.taxable, d.cgst, d.value) == ("PUR-1", "ES/1", date(2026, 3, 2), Decimal("1000.00"), Decimal("90.00"), Decimal("1180.00"))
    r = read_register(b"GSTIN of Supplier,Bill No,Bill Date,Taxable Amount,CGST,SGST,UTGST\n27AABCE1111F1ZD,B1,03/03/2026,100,9,9,0\n", "r.csv")
    assert r.docs[0].number == "B1" and r.docs[0].date == date(2026, 3, 3)


def test_missing_supplier_number_is_flagged_and_uses_the_voucher_number():
    r = read_register(csv("PUR-9,2026-03-03,27AABCE1111F1ZD,Eastgate,,,1000,0,90,90,1180"), "r.csv")
    assert "no_supplier_invoice_number" in r.docs[0].flags and r.docs[0].number == "PUR-9"


def test_bad_rows_are_rejected_one_by_one_with_the_row_number():
    r = read_register(csv("P1,2026-03-03,27AABCE1111F1ZD,E,A1,2026-03-02,100,0,9,9,118",
                          "P2,2026-03-03,27AABCE1111F1ZD,E,A2,notadate,100,0,9,9,118",
                          "P3,2026-03-03,27AABCE1111F1ZD,E,A3,2026-03-02,abc,0,9,9,118"), "r.csv")
    assert len(r.docs) == 1 and r.rejected_total == 2 and "row 3" in r.rejected[0] and "row 4" in r.rejected[1]


def test_missing_gstin_is_noted_not_fatal():
    r = read_register(csv("P1,2026-03-03,,E,A1,2026-03-02,100,0,9,9,118"), "r.csv")
    assert len(r.docs) == 1 and any("no supplier GSTIN" in p for p in r.problems)


def test_credit_note_type_column():
    r = read_register(csv("P1,2026-03-03,27AABCE1111F1ZD,E,A1,2026-03-02,100,0,9,9,118", head=HEAD.replace("Taxable Value", "Document Type,Taxable Value").replace("Supplier Invoice Date,", "Supplier Invoice Date,")).replace(b"2026-03-02,100", b"2026-03-02,Credit note,100"), "r.csv")
    assert r.docs[0].doc_type == "CRN"


@pytest.mark.parametrize("data,why", [(b"", "empty|no rows|header"), (b"Date,Reference,Description,Debit,Credit,Balance\n2026-01-01,x,y,1,,5\n", "purchase register|GSTIN")])
def test_not_a_register_is_refused_in_words(data, why):
    with pytest.raises((JournalFileError, Exception), match=why):
        read_register(data, "r.csv")


def test_formula_like_text_is_kept_as_text_only():
    r = read_register(csv("P1,2026-03-03,27AABCE1111F1ZD,=HYPERLINK(\"x\"),A1,2026-03-02,100,0,9,9,118"), "r.csv")
    assert r.docs[0].supplier_name.startswith("=")  # kept as data; the report writes it as text
