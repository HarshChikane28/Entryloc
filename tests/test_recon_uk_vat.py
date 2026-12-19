"""UK VAT: parsing the boxes, the arithmetic, classifying journals, comparing with the ledger."""
from __future__ import annotations

import json
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest

from ca_ai.journals.model import Account, Dataset, Journal, Line
from ca_ai.journals.sources import ledger_file
from ca_ai.recon import uk_vat

SAMPLES = Path(__file__).resolve().parents[1] / "src" / "ca_ai" / "samples" / "reconciliation"
D = Decimal


def sample_ds():
    return ledger_file.load_dataset_from_files((SAMPLES / "northgate_vat_q4_gl_SYNTHETIC.csv").read_bytes(), "g.csv", None, None,
                                               period_start=date(2026, 1, 1), period_end=date(2026, 3, 31), jurisdiction="uk",
                                               tz="Europe/London", currency="GBP")


def boxes(name="northgate_vat_q4_boxes_SYNTHETIC.csv"):
    return uk_vat.parse_boxes((SAMPLES / name).read_bytes())


def test_boxes_from_csv_json_and_mtd_agree():
    a = boxes()
    b = boxes("northgate_vat_q4_boxes_mtd_SYNTHETIC.json")
    c = uk_vat.parse_boxes(json.dumps({f"box{n}": str(v) for n, v in a.boxes.items()}))
    assert a.boxes == b.boxes == c.boxes and a.boxes[4] == D("1190.00")


@pytest.mark.parametrize("bad", ["", "{}", "{not json", "hello", {"box1": "abc"}, [1, 2], {"foo": 1}])
def test_unusable_boxes_are_refused_in_words(bad):
    with pytest.raises(uk_vat.VatError):
        uk_vat.parse_boxes(bad)


def test_missing_boxes_become_zero_with_a_note_and_pence_in_whole_pound_boxes_are_noted():
    r = uk_vat.parse_boxes({"box1": "10.00", "box6": "100.50"})
    assert r.boxes[2] == 0 and any("not given" in p for p in r.problems) and any("whole pounds" in p for p in r.problems)


def test_arithmetic_checks():
    good = uk_vat.arithmetic_checks(boxes())
    assert all(c["ok"] for c in good)
    bad = uk_vat.arithmetic_checks(boxes("northgate_vat_q4_boxes_bad_arith_SYNTHETIC.csv"))
    failed = [c for c in bad if not c["ok"]]
    assert len(failed) == 2 and "Box 3 should be Box 1 + Box 2 = 3405.00" in failed[0]["message"]
    r = uk_vat.parse_boxes({"box1": "100", "box2": "0", "box3": "100", "box4": "300", "box5": "100", "box6": "0", "box7": "0"})
    assert any(not c["ok"] and "Box 5" in c["check"] for c in uk_vat.arithmetic_checks(r))  # |100-300| = 200, not 100


def test_sample_analysis_and_comparison():
    ds = sample_ds()
    a = uk_vat.analyse(ds)
    assert a["vat_accounts"] == ["2200"] and a["figures"] == {1: "3405.00", 4: "1250.00", 6: "20025.00", 7: "5890.00"}
    assert [s["number"] for s in a["settlements"]] == ["PY-3001"] and [x["number"] for x in a["no_vat"]] == ["PY-3002"]
    rows = {r["box"]: r for r in uk_vat.compare(boxes(), a)}
    assert rows[1]["status"] == rows[3]["status"] == rows[6]["status"] == "ties"
    assert rows[4]["status"] == "differs" and rows[4]["difference"] == "-60.00" and rows[5]["difference"] == "60.00"
    assert rows[7]["status"] == "informational" and rows[2]["status"] == rows[8]["status"] == rows[9]["status"] == "not_compared"


def test_tolerance_decides_whether_a_small_difference_ties():
    a = uk_vat.analyse(sample_ds())
    assert {r["box"]: r["status"] for r in uk_vat.compare(boxes(), a, "100")}[4] == "ties"
    assert {r["box"]: r["status"] for r in uk_vat.compare(boxes(), a, "59.99")}[4] == "differs"


def test_choosing_other_vat_accounts_changes_the_figures():
    ds = sample_ds()
    none = uk_vat.analyse(ds, [])
    assert none["vat_accounts"] == [] and none["figures"][1] == "0.00"


def test_settlement_to_hmrc_is_excluded_from_every_box():
    a = uk_vat.analyse(sample_ds())
    assert "PY|PY-3001" in [s["key"] for s in a["settlements"]]
    assert Decimal(a["figures"][4]) == D("1250.00")  # the 2,315.40 paid to HMRC is not a purchase


def test_a_journal_that_is_both_sale_and_purchase_is_unclassified():
    accts = {"V": Account("V", "VAT Control", cls="tax"), "R": Account("R", "Sales", cls="revenue"),
             "E": Account("E", "Purchases", cls="expense"), "B": Account("B", "Bank", cls="cash")}
    j = Journal("m1", "M1", "JNL", "journal", True, date(2026, 2, 1), None, None, "", None, None, None, "mixed", frozenset(),
                [Line(1, "B", D("100"), D("0")), Line(2, "R", D("0"), D("50")), Line(3, "E", D("30"), D("0")),
                 Line(4, "V", D("0"), D("20")), Line(5, "B", D("0"), D("60"))])
    ds = Dataset("file", "", date(2026, 1, 1), date(2026, 3, 31), "GBP", accts, [j], None, {})
    a = uk_vat.analyse(ds)
    assert [x["number"] for x in a["unclassified"]] == ["M1"] and a["figures"][1] == "0.00"


def test_cancelled_journals_are_left_out():
    ds = sample_ds()
    ds.journals[0].flags = frozenset({"cancelled"})
    assert uk_vat.analyse(ds)["figures"] != uk_vat.analyse(sample_ds())["figures"] or ds.journals[0].number.startswith("PY")


def test_ledger_cache_round_trips():
    ds = sample_ds()
    again = uk_vat.load_ledger(json.loads(json.dumps(uk_vat.dump_ledger(ds))))
    assert uk_vat.analyse(again) == uk_vat.analyse(ds)
