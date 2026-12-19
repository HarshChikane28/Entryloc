"""Reading GSTR-2B: the portal's JSON, and the Excel (beta)."""
from __future__ import annotations

import json
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest

from ca_ai.recon import gstr2b

SAMPLES = Path(__file__).resolve().parents[1] / "src" / "ca_ai" / "samples" / "reconciliation"


def j(data):
    return json.dumps(data).encode()


def base(**docdata):
    return {"data": {"gstin": "27AAACR5055K1Z7", "rtnprd": "032026", "docdata": docdata}}


INV = {"ctin": "27AABCE1111F1ZD", "trdnm": "Eastgate Supplies", "supprd": "022026", "inv": [
    {"inum": "ES/1", "dt": "03-03-2026", "val": 59000.5, "pos": "27", "rev": "N", "itcavl": "Y",
     "items": [{"txval": 50000.25, "igst": 0, "cgst": 4500, "sgst": 4500, "cess": 0}, {"txval": 0.10, "cgst": 0.10}]}]}


def test_json_with_and_without_the_data_wrapper():
    wrapped = gstr2b.read_json(j(base(b2b=[INV])))
    bare = gstr2b.read_json(j(base(b2b=[INV])["data"]))
    assert [d.to_json() for d in wrapped.docs] == [d.to_json() for d in bare.docs]
    r = wrapped
    assert r.client_gstin == "27AAACR5055K1Z7" and r.period == "032026" and r.period_end == date(2026, 3, 31)
    d = r.docs[0]
    assert d.taxable == Decimal("50000.35") and d.cgst == Decimal("4500.10") and d.date == date(2026, 3, 3)


def test_money_is_exact_decimal_not_float():
    text = b'{"data":{"gstin":"27AAACR5055K1Z7","rtnprd":"032026","docdata":{"b2b":[{"ctin":"27AABCE1111F1ZD","inv":[{"inum":"A","dt":"01-03-2026","val":0.30,"items":[{"txval":0.1,"cgst":0.2}]}]}]}}}'
    d = gstr2b.read_json(text).docs[0]
    assert d.taxable + d.cgst == Decimal("0.30") and d.value == Decimal("0.30")


def test_credit_and_debit_notes():
    cdnr = {"ctin": "27AABCE1111F1ZD", "nt": [{"ntnum": "CN1", "typ": "C", "dt": "05-03-2026", "val": 118, "items": [{"txval": 100, "igst": 18}]},
                                              {"ntnum": "DN1", "typ": "D", "dt": "06-03-2026", "val": 118, "items": [{"txval": 100, "igst": 18}]}]}
    r = gstr2b.read_json(j(base(cdnr=[cdnr])))
    assert [d.doc_type for d in r.docs] == ["CRN", "DBN"]


def test_other_sections_are_counted_not_silently_dropped():
    r = gstr2b.read_json(j(base(b2b=[INV], b2ba=[{"x": 1}, {"x": 2}], isd=[], impg=[{"y": 1}])))
    assert r.not_reconciled == {"B2BA (amended invoices)": 2, "IMPG (import of goods)": 1}


@pytest.mark.parametrize("data,why", [(b"not json", "JSON"), (b"[1,2]", "docdata"), (b'{"data": {"x": 1}}', "docdata"),
                                      (b'{"docdata": {"foo": []}}', "neither b2b nor cdnr"), (b"\xff\xfe", "JSON")])
def test_not_a_2b_is_refused_in_words(data, why):
    with pytest.raises(gstr2b.Gstr2bError, match=why):
        gstr2b.read_json(data)


def test_bad_shape_is_refused_not_a_traceback():
    with pytest.raises(gstr2b.Gstr2bError):
        gstr2b.read_json(j(base(b2b=[{"ctin": "27AABCE1111F1ZD", "inv": [{"inum": "A", "items": "oops"}]}])))
    with pytest.raises(gstr2b.Gstr2bError):
        gstr2b.read_json(j(base(b2b=["text"])))


def test_huge_amount_is_refused_cleanly():
    with pytest.raises((gstr2b.Gstr2bError, ValueError)):
        gstr2b.read_json(j(base(b2b=[{"ctin": "X", "inv": [{"inum": "A", "dt": "01-03-2026", "items": [{"txval": 1e30}]}]}])))


def test_unreadable_date_is_none_not_a_crash():
    d = gstr2b.read_json(j(base(b2b=[{"ctin": "27AABCE1111F1ZD", "inv": [{"inum": "A", "dt": "garbage", "items": [{"txval": 1}]}]}]))).docs[0]
    assert d.date is None


def test_excel_and_json_of_the_sample_agree():
    a = gstr2b.read((SAMPLES / "riverside_gstr2b_032026_SYNTHETIC.json").read_bytes(), "x.json")
    b = gstr2b.read((SAMPLES / "riverside_gstr2b_032026_SYNTHETIC.xlsx").read_bytes(), "x.xlsx")
    key = lambda r: sorted((d.supplier_gstin, d.doc_type, d.number, str(d.date), str(d.taxable), str(d.igst), str(d.cgst), str(d.sgst)) for d in r.docs)  # noqa: E731
    assert key(a) == key(b) and b.beta and not a.beta
    assert any("beta" in p for p in b.problems)


def test_excel_without_the_right_sheets_or_headers_is_refused():
    import io
    import openpyxl
    wb = openpyxl.Workbook()
    wb.active.title = "Other"
    buf = io.BytesIO()
    wb.save(buf)
    with pytest.raises(gstr2b.Gstr2bError, match="no sheet"):
        gstr2b.read_excel(buf.getvalue(), "x.xlsx")
    wb = openpyxl.Workbook()
    wb.active.title = "B2B"
    wb.active.append(["hello", "world"])
    buf = io.BytesIO()
    wb.save(buf)
    with pytest.raises(gstr2b.Gstr2bError, match="header"):
        gstr2b.read_excel(buf.getvalue(), "x.xlsx")
    with pytest.raises(gstr2b.Gstr2bError, match="workbook"):
        gstr2b.read_excel(b"not a workbook", "x.xlsx")


def test_file_type_is_checked():
    with pytest.raises(gstr2b.Gstr2bError, match="JSON"):
        gstr2b.read(b"x", "gstr2b.pdf")
