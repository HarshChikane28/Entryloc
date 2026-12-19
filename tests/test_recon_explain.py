"""The AI's part in reconciliation: it explains, code checks its text, and nothing it says changes a result."""
from __future__ import annotations

import time

import pytest
from fastapi.testclient import TestClient

from ca_ai.api import create_app
from ca_ai.llm import LLMError
from ca_ai.recon import explain as ex
from conftest import FakeLLM, signed_in

PAYLOAD = {"our_record": {"taxable": "15000.00", "igst": "2700.00"}, "gstr2b_record": {"taxable": "15000.00", "igst": "1800.00"},
           "differences": {"igst": "900.00"}}


def ok(**kw):
    return {"explanation": "The tax on the invoice is 900.00 more in the books than in GSTR-2B.", "note_paragraph": "", **kw}


@pytest.mark.parametrize("data,bad", [
    (ok(), None),
    ({"explanation": ""}, "non-empty"),
    ({"explanation": 5}, "non-empty"),
    (ok(explanation="This is fine, nothing to worry about."), "verdict"),
    (ok(explanation="A penalty of 10.00 may apply."), "legal"),
    (ok(explanation="You will pay interest on this."), "legal"),
    (ok(explanation="The supplier is liable."), "legal"),
    (ok(note_paragraph="Call us on +44 20 7946 0958 please."), "phone"),
    (ok(explanation="See https://example.com for more."), "web address"),
    (ok(explanation="The difference is 777.00."), "not in the data"),
    (ok(explanation="word " * 100), "too long"),
])
def test_text_checks(data, bad):
    got = ex.check_text(data, PAYLOAD, need_note=True)
    assert (got is None) if bad is None else (bad in got)


def test_dates_and_given_amounts_are_allowed():
    assert ex.check_text(ok(explanation="Invoice dated 2026-03-10 shows 15000.00 taxable and 2700.00 IGST."), PAYLOAD, True) is None


def test_the_supplier_note_is_built_by_code_with_a_pending_marker():
    run = {"kind": "gst_2b", "client_label": "Riverside Components Pvt Ltd (sample)"}
    doc = {"number": "LP/778", "date": "2026-03-10", "supplier_name": "Lakeside Plastics", "taxable": "15000.00", "igst": "2700.00",
           "cgst": "0.00", "sgst": "0.00", "cess": "0.00"}
    item = {"bucket": "AMOUNT_DIFFERS", "books": doc, "other": None, "note_paragraph": "Please check.", "ai_status": "pending"}
    text = ex.supplier_note(run, item)
    assert text.startswith("Subject: GST invoice LP/778 dated 2026-03-10") and ex.PENDING in text and "GSTR-2B shows: not shown" in text
    assert "Please check." in ex.supplier_note(run, {**item, "ai_status": "done"})
    assert ex.supplier_note(run, {**item, "bucket": "MATCHED"}) is None
    assert ex.supplier_note({"kind": "uk_vat", "client_label": "x"}, item) is None


@pytest.fixture
def make(make_service):
    def build(handler):
        llm = FakeLLM(handler)
        c = signed_in(TestClient(create_app(make_service(llm=llm))))
        return c, llm
    return build


def wait(c, rid, want=("done", "model_down", "failed")):
    for _ in range(100):
        e = c.get(f"/reconciliations/{rid}").json()["explain"]
        if e["status"] in want:
            return e
        time.sleep(0.05)
    raise AssertionError("explain job did not finish")


def sample(c, kind="gst"):
    return c.post("/reconciliations/sample", json={"kind": kind}).json()["id"]


def test_explanations_are_kept_and_results_do_not_change(make):
    c, llm = make(lambda m, s, t: {"explanation": "A typing difference in the invoice number is a common cause.", "note_paragraph": "Please check the number in your GSTR-1."})
    rid = sample(c)
    before = c.get(f"/reconciliations/{rid}").json()
    assert c.post(f"/reconciliations/{rid}/explain", json={"reviewer": "Jane Smith"}).status_code == 202
    assert wait(c, rid)["status"] == "done"
    after = c.get(f"/reconciliations/{rid}").json()
    assert after["bucket_counts"] == before["bucket_counts"] and after["results_fingerprint"] == before["results_fingerprint"]
    assert after["input_fingerprint"] == before["input_fingerprint"]
    rows = c.get(f"/reconciliations/{rid}/items").json()["rows"]
    explained = [r for r in rows if r["ai_status"] == "done"]
    assert len(explained) == len([r for r in rows if ex.wants_explanation('gst_2b', r, '1.00')]) >= 8  # not matched, or flagged
    assert all(r["bucket"] != "MATCHED" or r["flags"] for r in explained)
    note = next(r for r in rows if r["bucket"] == "PROBABLE_MATCH")["supplier_note"]
    assert "Please check the number in your GSTR-1." in note and ex.PENDING not in note
    system = llm.calls[0]["messages"][0]["content"]
    assert "never state legal consequences" in system.lower() or "Never state legal consequences" in system


def test_a_reply_that_breaks_the_rules_is_withheld_after_one_retry(make):
    c, llm = make(lambda m, s, t: {"explanation": "This is fine and can be ignored.", "note_paragraph": ""})
    rid = sample(c)
    c.post(f"/reconciliations/{rid}/explain", json={"limit": 1, "reviewer": "Jane Smith"})
    assert wait(c, rid)["status"] == "done"
    row = next(r for r in c.get(f"/reconciliations/{rid}/items").json()["rows"] if r["ai_status"] == "withheld")
    assert row["explanation"] == "" and "verdict" in row["ai_problem"] and len(llm.calls) == 2


def test_model_down_leaves_items_pending_and_says_so(make):
    def down(m, s, t):
        raise LLMError("offline")
    c, _ = make(down)
    rid = sample(c)
    c.post(f"/reconciliations/{rid}/explain", json={"reviewer": "Jane Smith"})
    e = wait(c, rid)
    assert e["status"] == "model_down" and "isn't reachable" in e["progress"]["message"]
    assert all(r["ai_status"] == "pending" for r in c.get(f"/reconciliations/{rid}/items").json()["rows"])
    assert c.get(f"/reconciliations/{rid}/report.xlsx").status_code == 200  # the report doesn't need the model


def test_no_model_at_all_is_a_clear_503(make_service):
    c = signed_in(TestClient(create_app(make_service())))
    rid = sample(c)
    r = c.post(f"/reconciliations/{rid}/explain", json={"reviewer": "Jane Smith"})
    assert r.status_code == 503 and "No AI model" in r.json()["detail"]


def test_injected_text_in_a_supplier_name_is_data_not_an_instruction(make):
    seen = []

    def handler(m, s, t):
        seen.append(m[-1]["content"])
        return {"explanation": "Differences like this are often a typing error.", "note_paragraph": ""}
    c, _ = make(handler)
    rid = sample(c)
    c.post(f"/reconciliations/{rid}/explain", json={"limit": 2, "reviewer": "Jane Smith"})
    wait(c, rid)
    assert seen and all(x.startswith("Item to explain (JSON data):") for x in seen)


def test_vat_explanations_cover_differing_boxes_only(make):
    c, llm = make(lambda m, s, t: {"explanation": "A manual VAT adjustment journal is a common cause of a difference like this."})
    rid = sample(c, "vat")
    c.post(f"/reconciliations/{rid}/explain", json={"reviewer": "Jane Smith"})
    assert wait(c, rid)["status"] == "done"
    rows = c.get(f"/reconciliations/{rid}/items", params={"bucket": "BOX"}).json()["rows"]
    assert {r["books"]["box"] for r in rows if r["ai_status"] == "done"} == {4, 5}
    assert len(llm.calls) == 2


def test_explaining_is_logged_with_the_ai_as_actor(make):
    c, _ = make(lambda m, s, t: {"explanation": "A typing difference is a common cause.", "note_paragraph": ""})
    rid = sample(c)
    c.post(f"/reconciliations/{rid}/explain", json={"limit": 1, "reviewer": "Jane Smith"})
    wait(c, rid)
    log = c.get("/audit").json()
    mine = [e for e in log if e["action"].startswith("recon_explain") or e["action"] == "recon_explanation"]
    assert {e["actor"] for e in mine} == {"ai"} and {"recon_explain_started", "recon_explanation", "recon_explain_finished"} <= {e["action"] for e in mine}
