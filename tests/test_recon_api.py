"""Reconciliation over HTTP: routes, sign-in rule, access keys refused, uploads, decisions, activity log, report."""
from __future__ import annotations

import io
import json
from pathlib import Path

import openpyxl
import pytest
from fastapi.testclient import TestClient

from ca_ai.api import create_app
from conftest import signed_in

SAMPLES = Path(__file__).resolve().parents[1] / "src" / "ca_ai" / "samples" / "reconciliation"
TWOB = (SAMPLES / "riverside_gstr2b_032026_SYNTHETIC.json").read_bytes()
REG = (SAMPLES / "riverside_purchase_register_032026_SYNTHETIC.xlsx").read_bytes()
GL = (SAMPLES / "northgate_vat_q4_gl_SYNTHETIC.csv").read_bytes()
BOXES = (SAMPLES / "northgate_vat_q4_boxes_SYNTHETIC.csv").read_bytes()


@pytest.fixture
def client(make_service):
    return signed_in(TestClient(create_app(make_service())))


def gst(c, twob=TWOB, reg=REG, **data):
    files = {"gstr2b_file": ("gstr2b.json", twob, "application/json")}
    if reg is not None:
        files["books_file"] = ("register.xlsx", reg, "application/octet-stream")
    return c.post("/reconciliations/gst", data={"client_label": "Riverside Components Pvt Ltd", **data}, files=files)


def vat(c, gl=GL, boxes=BOXES, typed=None, **data):
    files = {}
    if gl is not None:
        files["gl_file"] = ("gl.csv", gl, "text/csv")
    if boxes is not None:
        files["boxes_file"] = ("boxes.csv", boxes, "text/csv")
    return c.post("/reconciliations/vat", data={"client_label": "Northgate Trading Ltd", "period_start": "2026-01-01",
                                                "period_end": "2026-03-31", "ledger_source": "file",
                                                **({"boxes": typed} if typed else {}), **data}, files=files)


def test_requires_sign_in_and_refuses_access_keys(client):
    anon = TestClient(client.app)
    assert anon.get("/reconciliations").status_code == 401 and anon.post("/reconciliations/sample", json={"kind": "gst"}).status_code == 401
    key = client.post("/users/me/keys", json={"name": "Laptop"}).json()["key"]
    k = TestClient(client.app)
    k.headers["Authorization"] = f"Bearer {key}"
    assert k.get("/reconciliations").status_code == 403 and k.post("/reconciliations/sample", json={"kind": "gst"}).status_code == 403


def test_gst_upload_flow(client):
    r = gst(client)
    assert r.status_code == 202, r.text
    v = client.get(f"/reconciliations/{r.json()['id']}").json()
    assert v["status"] == "done" and v["kind"] == "gst_2b" and v["summary"]["itc_at_risk"] == "9360.00"
    assert v["bucket_counts"]["MATCHED"] == 7 and v["period_label"] == "03/2026" and v["probable_open"] == 1
    assert v["params"]["tolerance"] == "1.00" and [s["role"] for s in v["sources"]] == ["gstr2b", "register"]
    assert any("27AAACR5055K1Z7" in p for p in v["problems"])  # the client GSTIN is shown, to be checked by a person
    assert len(v["input_fingerprint"]) == 64 and len(v["results_fingerprint"]) == 64


def test_the_same_files_twice_is_a_conflict_unless_allowed(client):
    first = gst(client).json()["id"]
    again = gst(client)
    assert again.status_code == 409 and str(first) in again.json()["detail"]
    ok = gst(client, allow_duplicate="true")
    assert ok.status_code == 202 and client.get(f"/reconciliations/{ok.json()['id']}").json()["params"]["duplicate_of"] == first


def test_gst_input_problems_are_400_never_500(client):
    assert gst(client, twob=b"not json").status_code == 400
    assert gst(client, twob=b"").status_code == 400
    assert gst(client, reg=None).status_code == 400
    assert gst(client, reg=b"Date,Reference,Description,Debit,Credit,Balance\n2026-01-01,x,y,1,,5\n").status_code == 400
    assert gst(client, tolerance="11").status_code == 400 and gst(client, tolerance="-1").status_code == 400
    assert gst(client, tolerance="abc").status_code == 400 and gst(client, tolerance="nan").status_code == 400
    assert gst(client, books_from="2026-04-01", books_to="2026-03-01").status_code == 400
    assert gst(client, books_from="garbage", books_to="2026-03-01").status_code == 400
    assert client.post("/reconciliations/gst", data={"client_label": "X"}).status_code == 422
    assert gst(client, client_label="").status_code == 400
    assert gst(client, books_source="bank").status_code == 400
    assert gst(client, company_id="999").status_code == 404


def test_tally_source_is_off_by_default_with_a_helpful_message(client):
    cid = client.post("/companies", json={"name": "Riverside Components Pvt Ltd", "tally_company": "Riverside", "software": "tally"}).json()["id"]
    r = gst(client, reg=None, books_source="tally", company_id=str(cid))
    assert r.status_code == 409 and "isn't switched on" in r.json()["detail"] and "Upload" in r.json()["detail"]
    assert client.get("/reconciliations/sources").json() == {"file": True, "tally": False, "quickbooks": True}


def test_decisions_on_probable_matches(client):
    rid = gst(client).json()["id"]
    pm = client.get(f"/reconciliations/{rid}/items", params={"bucket": "PROBABLE_MATCH"}).json()["rows"][0]
    base = f"/reconciliations/{rid}/items/{pm['item_no']}/decision"
    assert client.post(base, json={"decision": "maybe", "reviewer": "Jane Smith"}).status_code == 400
    assert client.post(f"/reconciliations/{rid}/items/1/decision", json={"decision": "confirm", "reviewer": "Jane Smith"}).status_code == 409
    assert client.post(f"/reconciliations/{rid}/items/9999/decision", json={"decision": "confirm", "reviewer": "Jane Smith"}).status_code == 404
    r = client.post(base, json={"decision": "confirm", "note": "same invoice", "reviewer": "Jane Smith"})
    assert r.status_code == 200 and r.json()["bucket"] == "MATCHED" and "confirmed_by_user" in r.json()["flags"] and r.json()["decision"] == "confirmed"
    assert client.post(base, json={"decision": "reject", "reviewer": "Jane Smith"}).status_code == 409
    v = client.get(f"/reconciliations/{rid}").json()
    assert v["bucket_counts"]["MATCHED"] == 8 and v["probable_open"] == 0 and v["summary"]["itc_at_risk"] == "9360.00"
    log = [e for e in client.get("/audit").json() if e["action"] == "recon_item_decided"]
    assert log and log[-1]["details"]["decision"] == "confirm" and log[-1]["details"]["results_fingerprint"] == v["results_fingerprint"]


def test_rejecting_splits_the_pair_and_adds_the_risk(client):
    rid = gst(client).json()["id"]
    pm = client.get(f"/reconciliations/{rid}/items", params={"bucket": "PROBABLE_MATCH"}).json()["rows"][0]
    before = client.get(f"/reconciliations/{rid}").json()
    r = client.post(f"/reconciliations/{rid}/items/{pm['item_no']}/decision", json={"decision": "reject", "reviewer": "Jane Smith"})
    assert r.status_code == 200 and r.json()["bucket"] == "IN_BOOKS_NOT_IN_2B" and r.json()["other"] is None
    v = client.get(f"/reconciliations/{rid}").json()
    assert v["bucket_counts"]["IN_2B_NOT_IN_BOOKS"] == before["bucket_counts"]["IN_2B_NOT_IN_BOOKS"] + 1
    assert v["summary"]["itc_at_risk"] == "10080.00" and v["results_fingerprint"] != before["results_fingerprint"]


def test_the_decision_is_recorded_under_the_signed_in_user_not_the_request_name(client):
    rid = gst(client).json()["id"]
    pm = client.get(f"/reconciliations/{rid}/items", params={"bucket": "PROBABLE_MATCH"}).json()["rows"][0]
    r = client.post(f"/reconciliations/{rid}/items/{pm['item_no']}/decision", json={"decision": "confirm", "reviewer": "someone else"})
    assert r.json()["decided_by"] == "CA Tester"
    assert [e for e in client.get("/audit").json() if e["action"] == "recon_item_decided"][-1]["actor"] == "ca:CA Tester"


def test_items_paging_and_bucket_filter(client):
    rid = gst(client).json()["id"]
    a = client.get(f"/reconciliations/{rid}/items", params={"limit": 5}).json()
    assert a["total"] == 14 and len(a["rows"]) == 5
    assert client.get(f"/reconciliations/{rid}/items", params={"bucket": "NOPE"}).status_code == 404
    assert client.get(f"/reconciliations/{rid}/items", params={"limit": 0}).status_code == 422
    assert client.get("/reconciliations/99999").status_code == 404 and client.get("/reconciliations/99999/items").status_code == 404
    only = client.get(f"/reconciliations/{rid}/items", params={"bucket": "MATCHED"}).json()
    assert only["total"] == 7 and all(r["bucket"] == "MATCHED" for r in only["rows"])


def test_vat_upload_flow_and_vat_accounts(client):
    r = vat(client)
    assert r.status_code == 202, r.text
    rid = r.json()["id"]
    v = client.get(f"/reconciliations/{rid}").json()
    assert v["status"] == "done" and v["summary"]["differing_boxes"] == [4, 5] and v["summary"]["arithmetic_ok"] is True
    accts = client.get(f"/reconciliations/{rid}/vat-accounts").json()
    assert accts["selected"] == ["2200"] and any(a["key"] == "1000" for a in accts["accounts"])
    r = client.put(f"/reconciliations/{rid}/vat-accounts", json={"accounts": [], "reviewer": "Jane Smith"})
    assert r.status_code == 200 and any("No VAT account" in p for p in r.json()["problems"])
    assert client.put(f"/reconciliations/{rid}/vat-accounts", json={"accounts": ["nope"], "reviewer": "Jane Smith"}).status_code == 400
    back = client.put(f"/reconciliations/{rid}/vat-accounts", json={"accounts": ["2200"], "reviewer": "Jane Smith"}).json()
    assert back["summary"]["differing_boxes"] == [4, 5] and not any("No VAT account" in p for p in back["problems"])
    actions = [e["action"] for e in client.get("/audit").json()]
    assert actions.count("recon_vat_accounts_changed") == 2


def test_vat_with_boxes_typed_in_and_inputs_checked(client):
    typed = json.dumps({f"box{n}": v for n, v in {1: "3405.00", 2: "0", 3: "3405.00", 4: "1190.00", 5: "2215.00", 6: "20025", 7: "5950", 8: "0", 9: "0"}.items()})
    r = vat(client, boxes=None, typed=typed)
    assert r.status_code == 202
    assert vat(client, boxes=None).status_code == 400
    assert vat(client, boxes=b"hello").status_code == 400
    assert vat(client, gl=None).status_code == 400
    assert vat(client, period_start="2026-04-01").status_code == 400
    assert vat(client, period_start="2020-01-01").status_code == 400
    assert vat(client, ledger_source="quickbooks").status_code == 409  # no company
    assert vat(client, gl=b"Date,Reference,Description,Debit,Credit,Balance\n2026-01-01,x,y,1,,5\n").status_code == 400
    r = client.post("/reconciliations/vat", data={"period_start": "2026-01-01", "period_end": "2026-03-31", "ledger_source": "file"},
                    files={"gl_file": ("gl.csv", GL, "text/csv"), "boxes_file": ("b.csv", BOXES, "text/csv")})
    assert r.status_code == 400


def test_vat_arithmetic_failure_is_reported_not_hidden(client):
    bad = (SAMPLES / "northgate_vat_q4_boxes_bad_arith_SYNTHETIC.csv").read_bytes()
    v = client.get(f"/reconciliations/{vat(client, boxes=bad).json()['id']}").json()
    assert v["summary"]["arithmetic_ok"] is False
    assert any("Box 3 should be Box 1 + Box 2" in c["message"] for c in v["summary"]["arithmetic"])


def test_a_failed_run_says_why(make_service):
    svc = make_service()
    c = signed_in(TestClient(create_app(svc)))
    rid = gst(c).json()["id"]
    (svc.settings.data_dir / "reconciliations" / f"run-{rid}" / "gstr2b-gstr2b.json").write_bytes(b"{broken")
    svc.reconciliation.process(rid)  # corrupt the stored 2B, then match again: the run fails with a message, never hangs
    v = c.get(f"/reconciliations/{rid}").json()
    assert v["status"] == "failed" and "JSON" in v["error"]
    assert c.post(f"/reconciliations/{rid}/explain", json={"reviewer": "x"}).status_code in (409, 503)
    assert c.get(f"/reconciliations/{rid}/report.xlsx").status_code == 409


def test_a_run_that_was_matching_when_entryloc_closed_is_marked_failed(make_service):
    svc = make_service()
    c = signed_in(TestClient(create_app(svc)))
    rid = gst(c).json()["id"]
    svc.reconciliation.repo.update_run(rid, status="loading")
    svc.reconciliation.mark_stale()
    assert c.get(f"/reconciliations/{rid}").json()["status"] == "failed"


def test_report_downloads_as_text_only_cells_with_ascii_header(client):
    reg = (SAMPLES / "riverside_purchase_register_032026_SYNTHETIC.csv").read_bytes().replace(
        b"Eastgate Supplies", b'"=HYPERLINK(""http://evil.example"",""x"")"')
    files = {"gstr2b_file": ("gstr2b.json", TWOB, "application/json"), "books_file": ("register.csv", reg, "text/csv")}
    rid = client.post("/reconciliations/gst", data={"client_label": "株式会社 Riverside"}, files=files).json()["id"]
    r = client.get(f"/reconciliations/{rid}/report.xlsx")
    assert r.status_code == 200 and "filename*=UTF-8''" in r.headers["content-disposition"]
    assert 'filename="entryloc-gst-reconciliation-Riverside-2026-03-31-run' in r.headers["content-disposition"]
    wb = openpyxl.load_workbook(io.BytesIO(r.content))
    for ws in wb.worksheets:
        for row in ws.iter_rows():
            for c in row:
                assert c.data_type != "f", (ws.title, c.coordinate)
    assert any(str(c.value).startswith("=HYPERLINK") for ws in wb.worksheets for row in ws.iter_rows() for c in row)
    assert [e["action"] for e in client.get("/audit").json()].count("recon_report_exported") == 1


def test_report_has_the_documented_sheets(client):
    rid = gst(client).json()["id"]
    wb = openpyxl.load_workbook(io.BytesIO(client.get(f"/reconciliations/{rid}/report.xlsx").content))
    assert wb.sheetnames == ["Cover", "Summary", "Matched", "Amount differs", "In books not in 2B", "In 2B not in books",
                             "Probable matches", "GSTIN mismatch", "Duplicates in books", "Duplicates in 2B",
                             "Not reconciled in v1", "Supplier notes", "Parameters", "Activity log"]
    cover = {r[0].value: r[1].value for r in wb["Cover"].iter_rows(min_row=2) if r[0].value}
    assert "Report only: no entries were made" in " ".join(str(c.value) for r in wb["Cover"].iter_rows() for c in r)
    assert cover["Client"] == "Riverside Components Pvt Ltd" and len(cover["Input fingerprint (SHA-256)"]) == 64
    rid = vat(client).json()["id"]
    wb = openpyxl.load_workbook(io.BytesIO(client.get(f"/reconciliations/{rid}/report.xlsx").content))
    assert wb.sheetnames[:4] == ["Cover", "Boxes", "Arithmetic checks", "VAT account lines"] and "Activity log" in wb.sheetnames


def test_the_activity_log_for_a_run_is_complete_and_the_chain_verifies(client):
    rid = gst(client).json()["id"]
    client.get(f"/reconciliations/{rid}/report.xlsx")
    mine = [e["action"] for e in client.get("/audit").json() if e["details"].get("run_id") == rid]
    assert mine == ["recon_run_created", "recon_loaded", "recon_matched", "recon_report_exported"]
    assert client.get("/audit/verify").json()["ok"] is True


def test_the_list_and_the_company_filter(client):
    a = gst(client).json()["id"]
    b = vat(client).json()["id"]
    assert {r["id"] for r in client.get("/reconciliations").json()} == {a, b}
    assert [r["id"] for r in client.get("/reconciliations", params={"kind": "uk_vat"}).json()] == [b]


def test_nothing_is_ever_sent_anywhere_or_posted(client, monkeypatch):
    import urllib.request
    calls = []
    monkeypatch.setattr(urllib.request, "urlopen", lambda *a, **k: calls.append(a) or (_ for _ in ()).throw(AssertionError("network")))
    gst(client)
    vat(client)
    assert calls == []


def test_reconciliation_never_writes_to_the_books(client):
    gst(client)
    actions = {e["action"] for e in client.get("/audit").json()}
    assert not {a for a in actions if "post" in a or "approve" in a or "import" in a or "send" in a}
