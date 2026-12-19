"""The GST matching algorithm: buckets, flags, ITC at risk, determinism."""
from __future__ import annotations

import random
from datetime import date
from decimal import Decimal

import pytest

from ca_ai.recon import gst_match as gm
from ca_ai.recon.gst_match import GstDoc

D = Decimal
G1, G2, G3 = "27AABCE1111F1ZD", "29AAACH2222G1ZZ", "24AABCL3333H1ZW"
PAN_A_MH, PAN_A_KA = "27AACCP6666L1ZU", "29AACCP6666L1ZQ"


def doc(side, gstin=G1, number="A1", d=date(2026, 3, 5), taxable="1000", igst="0", cgst="90", sgst="90", kind="INV", **kw):
    return GstDoc(side, f"{side}-{number}-{gstin}", gstin, "Eastgate Supplies", kind, number, d, D(taxable), D(igst), D(cgst), D(sgst),
                  D("0"), D(taxable) + D(igst) + D(cgst) + D(sgst), **kw)


def run(books, twob, tol="1.00", client="27AAACR5055K1Z7", end=date(2026, 3, 31)):
    return gm.match(books, twob, tol, client, end)


def only(items, bucket):
    return [i for i in items if i.bucket == bucket]


def test_exact_match():
    r = run([doc("books")], [doc("2b")])
    assert [i.bucket for i in r] == ["MATCHED"] and r[0].itc_at_risk == 0


def test_amount_differs_and_at_risk_is_books_over_2b_only():
    r = run([doc("books", igst="200", cgst="0", sgst="0")], [doc("2b", igst="100", cgst="0", sgst="0")])
    assert r[0].bucket == "AMOUNT_DIFFERS" and r[0].itc_at_risk == D("100") and r[0].diffs == {"igst": "100.00"}
    r = run([doc("books", igst="100", cgst="0", sgst="0")], [doc("2b", igst="200", cgst="0", sgst="0")])
    assert r[0].bucket == "AMOUNT_DIFFERS" and r[0].itc_at_risk == 0  # the 2B shows more than the books: no credit lost


def test_in_books_not_in_2b_and_the_reverse():
    r = run([doc("books", number="B1")], [doc("2b", number="Z9", gstin=G2, taxable="77")])
    assert {i.bucket for i in r} == {"IN_BOOKS_NOT_IN_2B", "IN_2B_NOT_IN_BOOKS"}
    assert only(r, "IN_BOOKS_NOT_IN_2B")[0].itc_at_risk == D("180")
    assert only(r, "IN_2B_NOT_IN_BOOKS")[0].itc_at_risk == 0


def test_tolerance_boundaries():
    for diff, bucket in ((D("1.00"), "MATCHED"), (D("1.01"), "AMOUNT_DIFFERS")):
        b = doc("books")
        t = doc("2b")
        t.cgst += diff
        assert run([b], [t])[0].bucket == bucket
    t = doc("2b")
    t.cgst += D("0.40")
    assert run([doc("books")], [t])[0].flags == ["rounding"]
    t = doc("2b")
    t.cgst += D("0.40")
    assert run([doc("books")], [t], tol="0")[0].bucket == "AMOUNT_DIFFERS"


def test_date_difference_is_a_flag_not_a_bucket():
    r = run([doc("books", d=date(2026, 3, 28))], [doc("2b", d=date(2026, 3, 27))])
    assert r[0].bucket == "MATCHED" and "date_differs" in r[0].flags


def test_formatting_variants_are_a_probable_match_to_confirm():
    r = run([doc("books", number="NL/0098/2025-26")], [doc("2b", number="NL-98")])
    assert [i.bucket for i in r] == ["PROBABLE_MATCH"] and r[0].reason == "number_format" and r[0].itc_at_risk == 0


def test_loose_match_needs_a_unique_pair_on_each_side():
    r = run([doc("books", number="NL/98"), doc("books", number="NL-098", d=date(2026, 3, 6))], [doc("2b", number="NL98")])
    assert "PROBABLE_MATCH" not in {i.bucket for i in r}


def test_same_amounts_different_number_is_probable_when_unique():
    r = run([doc("books", number="X-1")], [doc("2b", number="QQ77", d=date(2026, 3, 8))])
    assert r[0].bucket == "PROBABLE_MATCH" and r[0].reason == "same_amounts_number_differs"
    # more than 7 days apart: no pairing
    r = run([doc("books", number="X-1")], [doc("2b", number="QQ77", d=date(2026, 3, 20))])
    assert {i.bucket for i in r} == {"IN_BOOKS_NOT_IN_2B", "IN_2B_NOT_IN_BOOKS"}


def test_same_amounts_with_two_candidates_is_not_guessed():
    r = run([doc("books", number="X-1")], [doc("2b", number="QQ77"), doc("2b", number="QQ78")])
    assert "PROBABLE_MATCH" not in {i.bucket for i in r}


def test_gstin_mismatch_same_pan_and_state_flag():
    r = run([doc("books", gstin=PAN_A_MH, number="PT-1", cgst="0", sgst="0", igst="180")],
            [doc("2b", gstin=PAN_A_KA, number="PT-1", cgst="0", sgst="0", igst="180")])
    assert r[0].bucket == "GSTIN_MISMATCH" and "same_pan" in r[0].flags and r[0].itc_at_risk == D("180")
    r = run([doc("books", gstin=G1, number="PT-1")], [doc("2b", gstin=G2, number="PT-1")])
    assert r[0].bucket == "GSTIN_MISMATCH" and "different_pan" in r[0].flags


def test_gstin_mismatch_with_several_candidates_is_listed_not_paired():
    r = run([doc("books", gstin=G1, number="PT-1")], [doc("2b", gstin=G2, number="PT-1"), doc("2b", gstin=G3, number="PT-1")])
    assert "GSTIN_MISMATCH" not in {i.bucket for i in r}
    assert all("gstin_candidates" in i.flags for i in r)


def test_duplicates_pair_once():
    r = run([doc("books"), doc("books")], [doc("2b")])
    assert sorted(i.bucket for i in r) == ["DUPLICATE_IN_BOOKS", "MATCHED"]
    assert only(r, "DUPLICATE_IN_BOOKS")[0].itc_at_risk == D("180")
    r = run([doc("books")], [doc("2b"), doc("2b")])
    assert sorted(i.bucket for i in r) == ["DUPLICATE_IN_2B", "MATCHED"]


def test_duplicate_picks_the_copy_that_agrees():
    a, b = doc("books", cgst="50", sgst="50"), doc("books")
    r = run([a, b], [doc("2b")])
    m = only(r, "MATCHED")[0]
    assert m.books.cgst == D("90") and only(r, "DUPLICATE_IN_BOOKS")[0].books.cgst == D("50")


def test_credit_note_is_not_matched_with_an_invoice_and_carries_no_risk():
    r = run([doc("books", kind="CRN", number="C1")], [doc("2b", kind="INV", number="C1")])
    assert {i.bucket for i in r} == {"IN_BOOKS_NOT_IN_2B", "IN_2B_NOT_IN_BOOKS"}
    assert only(r, "IN_BOOKS_NOT_IN_2B")[0].itc_at_risk == 0


def test_flags():
    r = run([doc("books", gstin="27AAGCB7777M1ZX", number="B1")], [])
    assert "invalid_gstin" in r[0].flags
    r = run([doc("books", d=date(2026, 4, 2), number="B2")], [], end=date(2026, 3, 31))
    assert "outside_return_period" in r[0].flags
    r = run([doc("books")], [doc("2b", itc_available="N")])
    assert "itc_not_available_in_2b" in r[0].flags
    r = run([doc("books", reverse_charge=True)], [doc("2b")])
    assert "reverse_charge" in r[0].flags
    r = run([doc("books", igst="50")], [doc("2b", igst="50")])
    assert "both_igst_and_cgst" in r[0].flags
    r = run([doc("books", gstin=G2, cgst="90", sgst="90")], [doc("2b", gstin=G2)])  # supplier in 29, client in 27, CGST+SGST
    assert "tax_type_vs_state" in r[0].flags
    r = run([doc("books", flags=("no_supplier_invoice_number",), number="PUR-1")], [])
    assert "no_supplier_invoice_number" in r[0].flags


def test_a_register_row_without_a_supplier_number_is_never_paired_by_number():
    r = run([doc("books", flags=("no_supplier_invoice_number",), number="A1")], [doc("2b", number="A1")])
    assert "MATCHED" not in {i.bucket for i in r}


def test_confirm_and_reject_probable():
    r = run([doc("books", number="NL/0098/2025-26")], [doc("2b", number="NL-98")])
    (m,) = gm.decide(r[0], "confirm")
    assert m.bucket == "MATCHED" and "confirmed_by_user" in m.flags
    a, b = gm.decide(r[0], "reject")
    assert (a.bucket, b.bucket) == ("IN_BOOKS_NOT_IN_2B", "IN_2B_NOT_IN_BOOKS")
    with pytest.raises(ValueError):
        gm.decide(m, "confirm")
    with pytest.raises(ValueError):
        gm.decide(r[0], "maybe")


def test_every_document_is_used_at_most_once_and_none_is_lost():
    rnd = random.Random(7)
    nums = ["A1", "A-1", "A001", "B2", "B-2", "C3", "D4", "D4", "E5"]
    books = [doc("books", gstin=rnd.choice([G1, G2]), number=rnd.choice(nums), taxable=str(rnd.choice([100, 200]))) for _ in range(25)]
    twob = [doc("2b", gstin=rnd.choice([G1, G2]), number=rnd.choice(nums), taxable=str(rnd.choice([100, 200]))) for _ in range(25)]
    items = run(books, twob)
    assert sum(1 for i in items if i.books) == 25 and sum(1 for i in items if i.other) == 25
    assert len({id(i.books) for i in items if i.books}) == 25 and len({id(i.other) for i in items if i.other}) == 25


def test_result_does_not_depend_on_input_order():
    rnd = random.Random(11)
    nums = ["A1", "A-1", "B2", "B-2", "C3", "D4", "E5"]
    books = [doc("books", gstin=rnd.choice([G1, G2]), number=rnd.choice(nums), taxable=str(rnd.choice([100, 200]))) for _ in range(20)]
    twob = [doc("2b", gstin=rnd.choice([G1, G2]), number=rnd.choice(nums), taxable=str(rnd.choice([100, 200]))) for _ in range(20)]
    base = [i.to_json() for i in run(books, twob)]
    for seed in range(5):
        a, b = list(books), list(twob)
        random.Random(seed).shuffle(a)
        random.Random(seed + 1).shuffle(b)
        assert [i.to_json() for i in run(a, b)] == base


def test_summary_totals():
    r = run([doc("books", number="B1"), doc("books", number="M1")], [doc("2b", number="M1"), doc("2b", number="Z9", gstin=G2)])
    s = gm.summarise(r)
    assert s["buckets"]["MATCHED"]["count"] == 1 and s["itc_at_risk"] == "180.00"
    assert s["itc_per_books"] == "360.00" and s["itc_per_2b"] == "360.00" and s["itc_difference"] == "0.00"
    r = run([doc("books", kind="CRN", number="C1")], [doc("2b", kind="CRN", number="C1")])
    assert gm.summarise(r)["itc_per_books"] == "-180.00"
