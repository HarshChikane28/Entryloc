"""The Excel working paper: every sheet is there, text stays text, and the sample banner is on every sheet."""
from __future__ import annotations

import io

import openpyxl
import pytest
from fastapi.testclient import TestClient

from ca_ai.api import create_app
from ca_ai.journals import rules, workpaper
from ca_ai.service import WorkflowError
from conftest import FakeLLM, signed_in

ACTOR = "ca:CA Tester"
TB = b"Account,Opening,Closing\nRent,0.00,500.00\nBank,0.00,-500.00\n"


def load(data):
    return openpyxl.load_workbook(io.BytesIO(data))


def file_run(svc, narration, amount="500.00"):
    q = '"' + narration.replace('"', '""') + '"'
    gl = ("Date,Journal No,Account,Debit,Credit,Description,Posted By\n"
          f"2025-04-12,J1,Rent,{amount},,{q},jsmith\n2025-04-12,J1,Bank,,{amount},{q},jsmith\n").encode()
    tb = f"Account,Opening,Closing\nRent,0.00,{amount}\nBank,0.00,-{amount}\n".encode()
    v = svc.journal_testing.start_from_files(None, "Northgate Trading Ltd", "2025-04-01", "2026-03-31", "uk",
                                             ("gl.csv", gl), ("tb.csv", tb), None, "ymd", False, ACTOR)
    svc.journal_testing.load(v["id"])
    svc.journal_testing.run_tests(v["id"], ACTOR)
    return v["id"]


@pytest.fixture
def svc(make_service):
    return make_service(llm=FakeLLM(lambda m, s, t: {"reason": "Posted on a weekend day.", "evidence_to_check": "Ask who authorised it."}))


def test_sheets_and_sample_banner(svc):
    rid = svc.journal_testing.start_sample("main", ACTOR)["id"]
    wb = load(svc.journal_testing.workpaper(rid, ACTOR))
    expected = ["Cover", "Summary", "Completeness", "Parameters", "Definitions", *[t.id for t in rules.TESTS], "All exceptions",
                "Population", "Accounts", "Activity log"]
    assert wb.sheetnames == expected
    for ws in wb:
        assert ws["A1"].value.startswith("SYNTHETIC SAMPLE DATA"), ws.title
        assert "run" in ws["A2"].value
    cover = {r[0].value: r[1].value for r in wb["Cover"].iter_rows(min_row=4) if r[0].value}
    assert cover["Rules version"] == rules.RULES_VERSION and cover["Activity log chain"] == "verified"
    assert cover["Completeness"] == "complete" and "deterministic code" in cover["Statement"]
    assert cover["Prepared by"] in (None, "") and "Input fingerprint (SHA-256)" in cover


def test_real_run_has_no_banner_and_ties_to_results(svc):
    rid = file_run(svc, "Monthly rent")
    wb = load(svc.journal_testing.workpaper(rid, ACTOR))
    assert not str(wb["Cover"]["A1"].value).startswith("SYNTHETIC")
    summary = {r[0]: r for r in wb["Summary"].iter_rows(min_row=3, values_only=True)}
    view = svc.journal_testing.view(rid)
    for t in view["tests"]:
        assert summary[t["id"]][2] == t["status"]
        assert summary[t["id"]][7] == t["exception_count"]


@pytest.mark.parametrize("text", ["=HYPERLINK(\"http://x\",\"y\")", "+cmd|' /C calc'!A0", "-1+1", "@SUM(1,1)"])
def test_formula_like_text_stays_text(svc, text):
    rid = file_run(svc, text)
    wb = load(svc.journal_testing.workpaper(rid, ACTOR))
    found = 0
    for ws in wb:
        for row in ws.iter_rows():
            for c in row:
                assert c.data_type != "f", (ws.title, c.coordinate, c.value)
                if isinstance(c.value, str) and text in c.value:
                    found += 1
    assert found >= 2  # in the Population sheet at least


def test_illegal_characters_are_removed():
    out = io.BytesIO()
    wb = openpyxl.Workbook(write_only=True)
    ws = wb.create_sheet("t")
    ws.append([workpaper.safe_text(ws, "rent\x07 for \x0bApril =1+1")])
    wb.save(out)
    cell = load(out.getvalue())["t"]["A1"]
    assert cell.value == "rent for April =1+1" and cell.data_type != "f"


def test_money_is_numeric_and_huge_amounts_are_text(svc):
    ws = svc.journal_testing
    rid = file_run(svc, "x", amount="1234.56")
    wb = load(ws.workpaper(rid, ACTOR))
    pop = list(wb["Population"].iter_rows(min_row=3, values_only=True))
    assert any(r[9] == 1234.56 for r in pop)
    big = file_run(svc, "y", amount="12345678901234567.89")
    wb = load(ws.workpaper(big, ACTOR))
    pop = list(wb["Population"].iter_rows(min_row=3, values_only=True))
    assert any(r[9] == "12345678901234567.89" for r in pop)


def test_population_limit_message(svc, monkeypatch):
    rid = svc.journal_testing.start_sample("main", ACTOR)["id"]
    monkeypatch.setattr(workpaper, "MAX_POPULATION_LINES", 10)
    wb = load(svc.journal_testing.workpaper(rid, ACTOR))
    assert "Too many lines for one sheet" in wb["Population"]["A3"].value


def test_ai_text_and_status_are_in_the_paper(svc):
    rid = svc.journal_testing.start_sample("main", ACTOR)["id"]
    svc.journal_testing.start_explain(rid, ACTOR, 2)
    svc.journal_testing.explain(rid, 2, ACTOR)
    wb = load(svc.journal_testing.workpaper(rid, ACTOR))
    rows = list(wb["All exceptions"].iter_rows(min_row=4, values_only=True))
    assert any(r[13] == "done" and r[11] for r in rows)
    assert any(r[13] == "pending" for r in rows)
    assert sum(1 for r in wb["Activity log"].iter_rows(values_only=True) if r[3] == "jt_explanation") == 2


def test_activity_log_sheet_is_only_this_runs_entries(svc):
    a = svc.journal_testing.start_sample("main", ACTOR)["id"]
    b = svc.journal_testing.start_sample("incomplete", ACTOR)["id"]
    wb = load(svc.journal_testing.workpaper(a, ACTOR))
    ids = {r[4] for r in wb["Activity log"].iter_rows(min_row=4, values_only=True) if r[3] and str(r[3]).startswith("jt_")}
    assert all(f'"run_id":{a}' in d.replace(" ", "") for d in ids if d) and b != a


def test_export_is_logged_and_not_before_load(svc):
    rid = svc.journal_testing.start_sample("main", ACTOR)["id"]
    svc.journal_testing.workpaper(rid, ACTOR)
    assert [e for e in svc.audit.entries() if e["action"] == "jt_workpaper_exported"]
    v = svc.journal_testing.start_from_files(None, "X Ltd", "2025-04-01", "2026-03-31", "uk", ("gl.csv", b"Date,Account,Debit,Credit\n"),
                                             None, None, "ymd", False, ACTOR)
    with pytest.raises(WorkflowError) as e:
        svc.journal_testing.workpaper(v["id"], ACTOR)
    assert e.value.status == 409


def test_download_route(svc):
    c = signed_in(TestClient(create_app(svc)))
    rid = c.post("/journal-testing/sample", json={"variant": "main"}).json()["id"]
    r = c.get(f"/journal-testing/runs/{rid}/workpaper.xlsx")
    assert r.status_code == 200 and r.headers["content-type"].startswith("application/vnd.openxmlformats")
    assert f"run{rid}.xlsx" in r.headers["content-disposition"] and "northgate" in r.headers["content-disposition"].lower()
    assert load(r.content).sheetnames[0] == "Cover"
