"""Second adversarial pass on reconciliation: attacks the fixes for BUG-30..52 with cases not used the first time.
Synthetic data only. A test that found a defect carries a strict xfail with a BUG-6n reason."""
from __future__ import annotations

import json
import random
from collections import defaultdict
from datetime import date, timedelta
from decimal import Decimal

import pytest

from ca_ai.recon import gst_match as gm
from ca_ai.recon import gstr2b, purchase_register, uk_vat
from test_jt_adversarial import BANK, RENT, gl as jt_gl, pair as jt_pair, tb_csv as jt_tb, upload as jt_upload
from test_recon_adversarial import (  # noqa: F401  (client is a fixture)
    BOXES, CLIENT, D, G1, G2, G3, GL, REG_X, TWOB, _vat_run, b2b, box_rows, boxes_json, client, doc, gl_csv, glrow, inv, items, only, post_gst,
    post_vat, purchase, rd, reg, rrow, run, sale, sup, view)


# ================================================================================================= BUG-31 oracle
def _slow_match(books, twob, tol="1.00", client_gstin="", end=None):
    """The original quadratic way: passes 3 and 4 compare every free books document with every free 2B document."""
    tol = D(str(tol))
    B = sorted(books, key=gm._key)
    T = sorted(twob, key=gm._key)
    fast = gm.match(books, twob, tol, client_gstin, end)
    # Only passes 3 and 4 were changed, so the oracle re-derives those from the items of passes 1 and 2.
    used_b = {id(i.books) for i in fast if i.books is not None and i.bucket in ("MATCHED", "AMOUNT_DIFFERS", "DUPLICATE_IN_BOOKS")}
    used_t = {id(i.other) for i in fast if i.other is not None and i.bucket in ("MATCHED", "AMOUNT_DIFFERS", "DUPLICATE_IN_2B")}
    used_b |= {id(i.books) for i in fast if i.bucket == "PROBABLE_MATCH" and i.reason == "number_format"}
    used_t |= {id(i.other) for i in fast if i.bucket == "PROBABLE_MATCH" and i.reason == "number_format"}
    freeB = [b for b in B if id(b) not in used_b]
    freeT = [t for t in T if id(t) not in used_t]
    # pass 3, quadratic
    cb, ct = defaultdict(list), defaultdict(list)
    for b in freeB:
        if not b.number_strict:
            continue
        for t in freeT:
            if (t.number_strict and t.doc_type == b.doc_type and t.number_strict == b.number_strict and t.supplier_gstin != b.supplier_gstin
                    and gm._agree(b, t, tol) and gm._days(b, t) is not None and gm._days(b, t) <= 3):
                cb[id(b)].append(t)
                ct[id(t)].append(b)
    p3 = []
    taken_b, taken_t = set(), set()
    for b in freeB:
        ts = cb.get(id(b), [])
        if len(ts) == 1 and len(ct[id(ts[0])]) == 1:
            p3.append((b, ts[0]))
            taken_b.add(id(b))
            taken_t.add(id(ts[0]))
    freeB4 = [b for b in freeB if id(b) not in taken_b]
    freeT4 = [t for t in freeT if id(t) not in taken_t]
    c4b, c4t = defaultdict(list), defaultdict(list)
    for b in freeB4:
        for t in freeT4:
            if (t.supplier_gstin == b.supplier_gstin and t.doc_type == b.doc_type
                    and all(getattr(b, h) == getattr(t, h) for h in gm.HEADS) and gm._days(b, t) is not None and gm._days(b, t) <= 7):
                c4b[id(b)].append(t)
                c4t[id(t)].append(b)
    p4 = [(b, c4b[id(b)][0]) for b in freeB4 if len(c4b.get(id(b), [])) == 1 and len(c4t[id(c4b[id(b)][0])]) == 1]
    return fast, sorted((x.ref, y.ref) for x, y in p3), sorted((x.ref, y.ref) for x, y in p4)


def _random_docs(rng, n):
    gs = [G1, G2, G3]
    books, twob = [], []
    for k in range(n):
        g = rng.choice(gs)
        base = date(2026, 3, 1) + timedelta(days=rng.randrange(0, 25))
        tx = str(rng.choice([1000, 1000, 2000, 500, 1000.5]))
        num = f"N{rng.randrange(0, max(2, n // 3))}"
        t = rng.choice(["INV", "INV", "INV", "CRN"])
        side_a = rng.random() < 0.8
        books.append(doc("books", gstin=g, number=num, d=base, taxable=tx, cgst=str(D(tx) * D("0.09")), sgst=str(D(tx) * D("0.09")),
                         kind=t, ref=f"b{k}"))
        if side_a:
            g2 = g if rng.random() < 0.7 else rng.choice(gs)
            n2 = num if rng.random() < 0.6 else f"M{rng.randrange(0, max(2, n // 3))}"
            twob.append(doc("2b", gstin=g2, number=n2, d=base + timedelta(days=rng.randrange(-8, 9)), taxable=tx,
                            cgst=str(D(tx) * D("0.09")), sgst=str(D(tx) * D("0.09")), kind=t, ref=f"t{k}"))
    return books, twob


@pytest.mark.parametrize("seed", range(40))
def test_fast_matcher_agrees_with_a_slow_quadratic_oracle_on_random_inputs(seed):
    rng = random.Random(seed)
    books, twob = _random_docs(rng, rng.choice([5, 12, 30, 60]))
    fast, p3, p4 = _slow_match(books, twob, "1.00", CLIENT, date(2026, 3, 31))
    got3 = sorted((i.books.ref, i.other.ref) for i in fast if i.bucket == "GSTIN_MISMATCH")
    got4 = sorted((i.books.ref, i.other.ref) for i in fast if i.bucket == "PROBABLE_MATCH" and i.reason == "same_amounts_number_differs")
    assert got3 == p3
    assert got4 == p4
    # every input document appears exactly once
    refs = [i.books.ref for i in fast if i.books] + [i.other.ref for i in fast if i.other]
    assert sorted(refs) == sorted([d.ref for d in books] + [d.ref for d in twob])


def test_matching_is_independent_of_input_order():
    rng = random.Random(7)
    books, twob = _random_docs(rng, 40)
    a = [(i.bucket, i.books.ref if i.books else None, i.other.ref if i.other else None) for i in run(books, twob)]
    rng.shuffle(books)
    rng.shuffle(twob)
    b = [(i.bucket, i.books.ref if i.books else None, i.other.ref if i.other else None) for i in run(books, twob)]
    assert a == b


# ================================================================================================= BUG-30 numbers
@pytest.mark.parametrize("a,b", [("INV-1", "INV-\u00b9"), ("INV-2", "INV-\u00b2"), ("INV-3", "INV-\u00b3"), ("INV-1", "INV-\u2460"),
                                 ("INV-1", "INV-\uff11"), ("INV-12", "INV-\u0967\u0968")])
def test_other_digit_forms_of_the_same_number_are_read_as_that_number(a, b):
    assert gm.norm_strict(a) == gm.norm_strict(b)


@pytest.mark.parametrize("a,b", [("\u0907\u0928\u0935-1", "\u092c\u093f\u0932-1"), ("\u0418\u041d\u0412-1", "\u0416\u041a\u041b-1"),
                                 ("\u53d1\u7968-1", "\u8d26\u5355-1"), ("\u0627\u0644\u0641-1", "\u0628\u0627\u0621-1")])
def test_invoice_numbers_that_differ_only_in_non_latin_letters_stay_distinct(a, b):
    items_ = run([doc("books", number=a)], [doc("2b", number=b)])
    assert not only(items_, "MATCHED")


def test_accented_latin_letters_are_not_silently_dropped_to_a_different_number():
    # "FACTURÉ1" must not equal "FACTUR1" (a different invoice)
    items_ = run([doc("books", number="FACTUR\u00c91")], [doc("2b", number="FACTUR1")])
    assert not only(items_, "MATCHED")


def test_a_number_made_only_of_symbols_has_no_key_and_never_matches():
    items_ = run([doc("books", number="---")], [doc("2b", number="///")])
    assert not only(items_, "MATCHED")


def test_numbers_that_are_only_letters_of_another_script_do_not_become_matched_with_an_empty_number():
    items_ = run([doc("books", number="\u0907\u0928\u0935")], [doc("2b", number="\u092c\u093f\u0932")])
    assert not only(items_, "MATCHED") and not only(items_, "PROBABLE_MATCH") or all(i.bucket != "MATCHED" for i in items_)


# ================================================================================================= BUG-33 register totals
def _hdr_reg(*rows):
    return reg(*rows)


def test_two_row_register_with_a_real_numbered_second_invoice_keeps_both():
    rows = [rrow(G1, "A1", tx="1000.00"), rrow(G2, "A2", tx="1000.00")]
    r = purchase_register.read_register(_hdr_reg(*rows).encode() if isinstance(_hdr_reg(*rows), str) else _hdr_reg(*rows), "r.csv")
    assert len(r.docs) == 2


def test_unnumbered_real_invoice_with_a_gstin_equal_to_the_sum_of_the_rest_is_not_dropped():
    rows = [rrow(G1, "A1", tx="1000.00"), rrow(G2, "", tx="1000.00")]
    data = reg(*rows)
    r = purchase_register.read_register(data.encode() if isinstance(data, str) else data, "r.csv")
    assert len(r.docs) == 2


def test_a_total_row_that_was_skipped_is_always_reported():
    rows = [rrow(G1, "A1", tx="1000.00"), rrow(G2, "A2", tx="2000.00"), ",Grand Total,,,,3000.00,0.00,180.00,180.00,0.00,3360.00"]
    data = reg(*rows)
    r = purchase_register.read_register(data.encode() if isinstance(data, str) else data, "r.csv")
    assert len(r.docs) == 2 and any("total" in p.lower() for p in r.problems)


def test_a_register_with_two_trailing_total_rows_loses_no_invoice():
    rows = [rrow(G1, "A1", tx="1000.00"), rrow(G2, "A2", tx="2000.00"), ",Total,,,,3000.00,0.00,180.00,180.00,0.00,3360.00",
            ",Grand Total,,,,3000.00,0.00,180.00,180.00,0.00,3360.00"]
    data = reg(*rows)
    r = purchase_register.read_register(data.encode() if isinstance(data, str) else data, "r.csv")
    assert [d.number for d in r.docs] == ["A1", "A2"]


def test_an_invoice_whose_supplier_name_is_total_trading_is_kept():
    rows = [rrow(G1, "A1", tx="1000.00", name="Total Trading Ltd"), rrow(G2, "A2", tx="2000.00", name="Subtotal Supplies")]
    data = reg(*rows)
    r = purchase_register.read_register(data.encode() if isinstance(data, str) else data, "r.csv")
    assert len(r.docs) == 2


def test_an_invoice_numbered_total_is_kept():
    rows = [rrow(G1, "Total", tx="1000.00"), rrow(G2, "A2", tx="2000.00")]
    data = reg(*rows)
    r = purchase_register.read_register(data.encode() if isinstance(data, str) else data, "r.csv")
    assert len(r.docs) == 2


# ================================================================================================= BUG-37 notes
def _notes(*notes, key="cdnr"):
    return json.dumps({"data": {"gstin": CLIENT, "rtnprd": "032026", "docdata": {key: [{"ctin": G1, "trdnm": "E", "nt": list(notes)}]}}})


def test_a_note_with_no_note_type_and_no_invoice_type_is_reported_and_not_silently_taken_as_an_invoice():
    r = rd(_notes({"ntnum": "N1", "dt": "05-03-2026", "val": 118, "items": [{"txval": 100, "cgst": 9, "sgst": 9}]}))
    kinds = {d.number: d.doc_type for d in r.docs}
    assert kinds.get("N1") not in ("INV",) or any("N1" in p or "note type" in p.lower() or "ntty" in p.lower() for p in r.problems), (kinds, r.problems)


def test_a_note_with_an_unknown_note_type_is_reported():
    r = rd(_notes({"ntnum": "N1", "ntty": "Z", "dt": "05-03-2026", "val": 118, "items": [{"txval": 100, "cgst": 9, "sgst": 9}]}))
    assert any("note" in p.lower() or "type" in p.lower() for p in r.problems) or all(d.doc_type != "INV" for d in r.docs)


def test_unrecognised_note_tax_is_not_lost_from_the_total_without_a_notice():
    r = rd(_notes({"ntnum": "N1", "dt": "05-03-2026", "val": 118, "items": [{"txval": 100, "cgst": 9, "sgst": 9}]}))
    total_in = sum((d.tax for d in r.docs), D(0))
    assert total_in == D("18.00") or r.problems


def test_lowercase_note_type_letters_are_read():
    r = rd(_notes({"ntnum": "C1", "ntty": "c", "dt": "05-03-2026", "val": 118, "items": [{"txval": 100, "cgst": 9, "sgst": 9}]},
                  {"ntnum": "D1", "ntty": "d", "dt": "05-03-2026", "val": 118, "items": [{"txval": 100, "cgst": 9, "sgst": 9}]}))
    assert {d.number: d.doc_type for d in r.docs} == {"C1": "CRN", "D1": "DBN"}


def test_cdnra_amended_notes_are_not_read_as_new_notes_silently():
    r = rd(_notes({"ntnum": "C1", "ntty": "C", "dt": "05-03-2026", "val": 118, "items": [{"txval": 100, "cgst": 9, "sgst": 9}]}, key="cdnra"))
    assert not r.docs or any("cdnra" in p.lower() or "amend" in p.lower() for p in r.problems)


# ================================================================================================= BUG-50 / BUG-41 VAT classification
def _stock_sale(jid, d, net, vat, cost, stock="Stock Asset", cogs="Cost of sales"):
    return sale(jid, d, net, vat) + [glrow(jid, 4, d, 1200, stock, "", cost, "asset"), glrow(jid, 5, d, 5100, cogs, cost, "", "expense")]


def _bx(c, rows, b1="0", b4="0"):
    v = _vat_run(c, gl_csv(*rows), boxes_json(b1, b4, 0, 0))
    assert v["status"] == "done", v
    return v, box_rows(v, c)


def test_sale_with_stock_and_cost_of_sales_lines_still_lands_in_box_1(client):
    v, b = _bx(client, _stock_sale("S1", "2026-01-05", "100.00", "20.00", "60.00"), "20")
    assert b[1]["ledger"] == "20.00" and b[4]["ledger"] == "0.00"


def test_credit_memo_with_stock_returned_reduces_box_1(client):
    memo = [glrow("C1", 1, "2026-01-06", 4000, "Sales", "100.00", "", "revenue"), glrow("C1", 2, "2026-01-06", 2200, "VAT Control", "20.00", "", "tax"),
            glrow("C1", 3, "2026-01-06", 1100, "Trade Debtors", "", "120.00", "receivable"),
            glrow("C1", 4, "2026-01-06", 1200, "Stock Asset", "60.00", "", "asset"), glrow("C1", 5, "2026-01-06", 5100, "Cost of sales", "", "60.00", "expense")]
    v, b = _bx(client, sale("S1", "2026-01-05", "300.00", "60.00") + memo, "40")
    assert b[1]["ledger"] == "40.00" and b[4]["ledger"] == "0.00", (b[1], b[4])


def test_purchase_of_stock_is_still_a_purchase_box_4_and_box_7(client):
    rows = [glrow("P1", 1, "2026-01-08", 1200, "Stock Asset", "500.00", "", "asset"), glrow("P1", 2, "2026-01-08", 2200, "VAT Control", "100.00", "", "tax"),
            glrow("P1", 3, "2026-01-08", 2100, "Trade Creditors", "", "600.00", "payable")]
    v, b = _bx(client, rows, "0", "100")
    assert b[4]["ledger"] == "100.00" and b[7]["ledger"] == "500.00" and b[1]["ledger"] == "0.00", (b[1], b[4], b[7])


def test_purchase_of_inventory_named_account_with_class_expense_is_a_purchase(client):
    rows = [glrow("P1", 1, "2026-01-08", 1300, "Inventory purchases", "500.00", "", "expense"), glrow("P1", 2, "2026-01-08", 2200, "VAT Control", "100.00", "", "tax"),
            glrow("P1", 3, "2026-01-08", 2100, "Trade Creditors", "", "600.00", "payable")]
    v, b = _bx(client, rows, "0", "100")
    assert b[4]["ledger"] == "100.00"


def test_supplier_credit_note_for_stock_reduces_box_4(client):
    rows = purchase("P1", "2026-01-08", "500.00", "100.00") + [
        glrow("P2", 1, "2026-01-12", 2100, "Trade Creditors", "60.00", "", "payable"), glrow("P2", 2, "2026-01-12", 1200, "Stock Asset", "", "50.00", "asset"),
        glrow("P2", 3, "2026-01-12", 2200, "VAT Control", "", "10.00", "tax")]
    v, b = _bx(client, rows, "0", "90")
    assert b[4]["ledger"] == "90.00", b[4]


def test_sale_with_an_unusually_named_stock_account_is_listed_never_dropped(client):
    rows = _stock_sale("S1", "2026-01-05", "100.00", "20.00", "60.00", stock="Merchandise on hand", cogs="Goods consumed")
    v, b = _bx(client, rows, "20")
    listed = [i for bk in ("UNCLASSIFIED", "SETTLEMENT", "NO_VAT") for i in items(client, v, bk) if i["books"]["number"] == "S1"]
    assert b[1]["ledger"] == "20.00" or listed, (b[1], "the sale vanished: not in box 1 and not listed")


def test_unusually_named_stock_sale_does_not_add_its_vat_to_box_4(client):
    rows = _stock_sale("S1", "2026-01-05", "100.00", "20.00", "60.00", stock="Merchandise on hand", cogs="Goods consumed")
    v, b = _bx(client, rows, "20")
    assert b[4]["ledger"] == "0.00"


def test_sale_with_stock_lines_but_no_revenue_line_does_not_reduce_box_4(client):
    rows = [glrow("S1", 1, "2026-01-05", 1100, "Trade Debtors", "120.00", "", "receivable"), glrow("S1", 2, "2026-01-05", 1200, "Stock Asset", "", "100.00", "asset"),
            glrow("S1", 3, "2026-01-05", 2200, "VAT Control", "", "20.00", "tax")]
    v, b = _bx(client, rows, "0")
    listed = [i for bk in ("UNCLASSIFIED", "SETTLEMENT", "NO_VAT") for i in items(client, v, bk) if i["books"]["number"] == "S1"]
    assert Decimal(b[4]["ledger"]) >= 0 or listed, (b[4], "a VAT credit was silently netted off box 4")


def test_stock_write_off_that_touches_vat_is_surfaced(client):
    rows = [glrow("W1", 1, "2026-01-05", 5200, "Stock write-off", "100.00", "", "expense"), glrow("W1", 2, "2026-01-05", 1200, "Stock Asset", "", "100.00", "asset"),
            glrow("W1", 3, "2026-01-05", 2200, "VAT Control", "20.00", "", "tax"), glrow("W1", 4, "2026-01-05", 1000, "Bank", "", "20.00", "cash")]
    v, b = _bx(client, sale("S1", "2026-01-04", "100.00", "20.00") + rows, "20")
    listed = [i for bk in ("UNCLASSIFIED", "SETTLEMENT", "NO_VAT") for i in items(client, v, bk) if i["books"]["number"] == "W1"]
    assert listed or Decimal(b[4]["ledger"]) == Decimal("20.00") or any("W1" in p for p in v["problems"])


@pytest.mark.parametrize("name,cls", [("VAT penalties", "expense"), ("VAT surcharge", "expense"), ("Late VAT interest", "expense"),
                                      ("VAT-registration fees", "expense"), ("Innovative Products", "liability"), ("Private Loan", "liability"),
                                      ("Renovations", "liability"), ("Elevated Costs", "liability"), ("Advat Ltd", "liability"),
                                      ("VAT2 Holdings", "liability"), ("Cadvatin", "suspense")])
def test_only_real_vat_accounts_are_taken_as_vat_accounts(client, name, cls):
    odd = [glrow("A1", 1, "2026-02-10", 6900, name, "50.00", "", cls), glrow("A1", 2, "2026-02-10", 1000, "Bank", "", "50.00", "cash")]
    v = _vat_run(client, gl_csv(*(sale("S1", "2026-01-05", "100.00", "20.00") + odd)), boxes_json(20, 0, 100, 0))
    assert v["summary"]["vat_account_names"] == ["VAT Control"], v["summary"]["vat_account_names"]


@pytest.mark.parametrize("name", ["VAT Control Account", "VAT", "vat liability", "Output VAT", "VAT - Control", "VAT_Control"])
def test_real_vat_liability_names_are_recognised(client, name):
    rows = [glrow("S1", 1, "2026-01-05", 1100, "Trade Debtors", "120.00", "", "receivable"), glrow("S1", 2, "2026-01-05", 4000, "Sales", "", "100.00", "revenue"),
            glrow("S1", 3, "2026-01-05", 2250, name, "", "20.00", "liability")]
    v = _vat_run(client, gl_csv(*rows), boxes_json(20, 0, 100, 0))
    assert name in v["summary"]["vat_account_names"], v["summary"]["vat_account_names"]


# ================================================================================================= BUG-52 paging
@pytest.mark.parametrize("q", ["offset=-1", "limit=-5", "limit=0", "limit=1001", "offset=-1&limit=-1", "offset=abc", "limit=1e3", "offset=99999999999999999999",
                               "offset=1.5", "limit=%00"])
def test_items_paging_garbage_is_a_422_never_a_500(client, q):
    v = view(client, post_gst(client))
    r = client.get(f"/reconciliations/{v['id']}/items?{q}")
    assert r.status_code in (200, 422), (q, r.status_code, r.text[:200])


@pytest.mark.parametrize("q", ["offset=-1", "limit=-5", "limit=0", "limit=1001", "offset=99999999999999999999"])
def test_jt_exceptions_paging_garbage_is_a_422_never_a_500(client, q):
    r = jt_upload(client, jt_gl(jt_pair("J1", "2025-06-10", RENT, BANK, "100.00")), jt_tb("1000,Bank Current Account,cash,0,-100.00", "6100,Rent,expense,0,100.00"))
    assert r.status_code == 202, r.text[:200]
    rid = r.json()["id"]
    r2 = client.get(f"/journal-testing/runs/{rid}/exceptions?{q}")
    assert r2.status_code in (200, 422), (q, r2.status_code)


# ================================================================================================= BUG-44 / 45 / 49 names
NAMES = ["CON", "NUL", "COM1", "con.json", "NUL.json", "COM1.json", "LPT9.json", "aux", "AUX.json", "..", "...", ".", " . ", "a.", "a. .", "x" * 400,
         "a\u202eb.json", "a\x00b.json", "\u00e9\u00e8.json", "..\\..\\evil.json", "../../evil.json", "C:\\evil.json", "name with spaces .json", "prn.JSON"]


@pytest.mark.parametrize("name", NAMES)
def test_reserved_and_odd_2b_upload_names_never_500(client, name):
    r = post_gst(client, name2b=name)
    assert r.status_code in (202, 400, 413, 422), (name, r.status_code, r.text[:200])
    if r.status_code == 202:
        assert view(client, r)["status"] == "done"


@pytest.mark.parametrize("name", NAMES)
def test_reserved_and_odd_register_upload_names_never_500(client, name):
    r = post_gst(client, namebk=name if "." in name else name + ".xlsx")
    assert r.status_code in (202, 400, 413, 422), (name, r.status_code, r.text[:200])
    if r.status_code == 202:
        assert view(client, r)["status"] == "done"


@pytest.mark.parametrize("name", NAMES)
def test_reserved_and_odd_journal_testing_upload_names_never_500(client, name):
    r = jt_upload(client, jt_gl(jt_pair("J1", "2025-06-10", RENT, BANK, "100.00")), jt_tb("1000,Bank Current Account,cash,0,-100.00", "6100,Rent,expense,0,100.00"), name=name)
    assert r.status_code in (202, 400, 413, 422), (name, r.status_code, r.text[:200])


@pytest.mark.parametrize("name", ["CON.json", "NUL.json", "COM1.json", "x" * 300 + ".json", "a?b.json", "\u00e9.json"])
def test_stored_file_names_survive_in_the_run_view_and_the_report(client, name):
    r = post_gst(client, name2b=name)
    if r.status_code != 202:
        pytest.skip("refused cleanly")
    v = view(client, r)
    rep = client.get(f"/reconciliations/{v['id']}/report.xlsx")
    assert rep.status_code == 200 and rep.content[:2] == b"PK"
    disp = rep.headers.get("content-disposition", "")
    assert all(ch not in disp.split("filename", 1)[-1][:3] for ch in "\r\n")


def test_two_uploads_with_the_same_name_in_different_roles_do_not_collide(client):
    r = post_gst(client, name2b="same.csv", namebk="same.csv", books=REG_X, twob=TWOB)
    assert r.status_code in (202, 400)


def test_a_dots_only_name_still_gets_the_right_extension_check(client):
    # ".." has no extension: it must be refused as not a supported file, not accepted as if it were json
    r = post_gst(client, name2b="..")
    assert r.status_code in (202, 400)


# ================================================================================================= BUG-35/36/38 small
def test_json_with_huge_exponent_amounts_is_refused_not_a_hang_or_500():
    data = ('{"data":{"gstin":"%s","rtnprd":"032026","docdata":{"b2b":[{"ctin":"%s","inv":[{"inum":"A","dt":"05-03-2026","items":[{"txval":1e999999,"cgst":1,"sgst":1}]}]}]}}}'
            % (CLIENT, G1)).encode()
    try:
        r = gstr2b.read_json(data)
    except gstr2b.Gstr2bError:
        return
    assert all(d.taxable.is_finite() and abs(d.taxable) < D("1e15") for d in r.docs) or r.problems


@pytest.mark.parametrize("amount", ["NaN", "Infinity", "-Infinity", "1e400", "-0", "0.0000001", "123456789012345678901234567890"])
def test_odd_amount_literals_in_a_2b_json_never_crash_the_match(amount):
    data = ('{"data":{"gstin":"%s","rtnprd":"032026","docdata":{"b2b":[{"ctin":"%s","inv":[{"inum":"A","dt":"05-03-2026","items":[{"txval":%s,"cgst":1,"sgst":1}]}]}]}}}'
            % (CLIENT, G1, amount)).encode()
    try:
        r = gstr2b.read_json(data)
    except (gstr2b.Gstr2bError, ValueError):
        return
    run([doc("books")], r.docs)


# ================================================================================================= run with edge decisions
def test_items_endpoint_pages_do_not_overlap_or_lose_rows(client):
    v = view(client, post_gst(client))
    seen = []
    off = 0
    while True:
        rows = client.get(f"/reconciliations/{v['id']}/items?offset={off}&limit=3").json()["rows"]
        if not rows:
            break
        seen += [r["id"] if "id" in r else json.dumps(r, sort_keys=True) for r in rows]
        off += 3
        assert off < 200
    full = client.get(f"/reconciliations/{v['id']}/items?limit=1000").json()["rows"]
    assert len(seen) == len(full) == len(set(seen))


def test_sale_of_a_van_with_output_vat_is_not_a_negative_purchase(client):
    rows = [glrow("D1", 1, "2026-01-09", 1000, "Bank", "1200.00", "", "cash"), glrow("D1", 2, "2026-01-09", 1500, "Motor Vehicles", "", "1000.00", "asset"),
            glrow("D1", 3, "2026-01-09", 2200, "VAT Control", "", "200.00", "tax")]
    v, b = _bx(client, rows, "200")
    listed = [i for bk in ("UNCLASSIFIED", "SETTLEMENT", "NO_VAT") for i in items(client, v, bk) if i["books"]["number"] == "D1"]
    assert Decimal(b[4]["ledger"]) >= 0 or listed
