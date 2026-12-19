"""Audit mode runs: loading, completeness gate, classes, parameters, the activity log and restart handling."""
from __future__ import annotations

import pytest

from ca_ai.journals import rules, validation
from ca_ai.journals.repo import JtRepo
from ca_ai.service import WorkflowError

ACTOR = "user:jsmith"


@pytest.fixture
def svc(make_service):
    return make_service()


def actions(svc, name=None):
    es = [e for e in svc.audit.entries() if e.get("action", "").startswith("jt_")]
    return [e for e in es if name is None or e["action"] == name]


def small_csv(extra="") -> bytes:
    return ("Date,Journal No,Account,Debit,Credit,Description,Posted By\n"
            "2025-04-10,J1,Rent,500.00,,Rent,jsmith\n2025-04-10,J1,Bank,,500.00,Rent,jsmith\n" + extra).encode()


TB = b"Account,Opening,Closing\nRent,0.00,500.00\nBank,0.00,-500.00\n"


def start_files(svc, gl=None, tb=TB, **kw):
    gl = ("gl.csv", small_csv()) if gl is None else (gl if isinstance(gl, tuple) else ("gl.csv", gl))
    args = dict(company_id=None, client_label="Northgate Trading Ltd", period_start="2025-04-01", period_end="2026-03-31",
                jurisdiction="uk", gl=gl, tb=("tb.csv", tb) if tb else None, column_map=None, date_order="ymd",
                allow_duplicate=False, actor=ACTOR)
    args.update(kw)
    view = svc.journal_testing.start_from_files(**args)
    svc.journal_testing.load(view["id"])
    return svc.journal_testing.view(view["id"])


def test_sample_main_runs_all_tests(svc):
    v = svc.journal_testing.start_sample("main", ACTOR)
    assert v["status"] == "tested" and v["completeness"]["status"] == "complete" and v["is_sample"]
    assert v["counts"]["journals"] == 661
    assert all(t["status"] != "not_run" for t in v["tests"])
    assert svc.journal_testing.validation(v["id"])["passed"]


def test_sample_incomplete_is_blocked_until_override(svc):
    v = svc.journal_testing.start_sample("incomplete", ACTOR)
    assert v["status"] == "loaded" and v["completeness"]["status"] == "not_complete"
    with pytest.raises(WorkflowError) as e:
        svc.journal_testing.run_tests(v["id"], ACTOR)
    assert e.value.status == 409
    assert svc.journal_testing.validation(v["id"])["passed"]  # the gate itself is what the pack expects
    with pytest.raises(WorkflowError):
        svc.journal_testing.run_tests(v["id"], ACTOR, override_reason="too short")
    assert svc.journal_testing.view(v["id"])["status"] == "loaded"
    v = svc.journal_testing.run_tests(v["id"], ACTOR, override_reason="Client sent the ledger as-is; difference known")
    assert v["status"] == "tested" and v["override"]["by"] == "jsmith"
    assert len(actions(svc, "jt_completeness_override")) == 1
    failed = [i["what"] for i in svc.journal_testing.validation(v["id"])["items"] if not i["ok"]]
    assert failed == ["Tests are gated until completeness is shown"]


def test_sample_unbalanced_variant_validates(svc):
    v = svc.journal_testing.start_sample("unbalanced", ACTOR)
    assert v["status"] == "tested" and v["override"]
    assert svc.journal_testing.validation(v["id"])["passed"]


def test_file_run_roundtrip_gives_same_results_as_memory(svc):
    v = start_files(svc)
    assert v["status"] == "loaded" and v["completeness"]["status"] == "complete"
    v = svc.journal_testing.run_tests(v["id"], ACTOR)
    assert v["status"] == "tested" and v["results_fingerprint"]
    again = svc.journal_testing.run_tests(v["id"], ACTOR)
    assert again["results_fingerprint"] == v["results_fingerprint"]
    ds = JtRepo(svc.store).load_dataset(v["id"])
    assert len(ds.journals) == 1 and ds.journals[0].lines[0].debit == 500


def test_actions_logged_and_chain_verifies(svc):
    v = start_files(svc)
    svc.journal_testing.run_tests(v["id"], ACTOR)
    names = [e["action"] for e in actions(svc)]
    for a in ("jt_run_created", "jt_data_loaded", "jt_completeness", "jt_tests_run"):
        assert a in names
    ok, problems = svc.audit.verify()
    assert ok, problems


def test_duplicate_files_conflict_unless_allowed(svc):
    start_files(svc)
    with pytest.raises(WorkflowError) as e:
        start_files(svc)
    assert e.value.status == 409
    assert start_files(svc, allow_duplicate=True)["status"] == "loaded"


def test_bad_file_marks_run_failed(svc):
    v = start_files(svc, gl=b"just,some\nrandom,words\n", tb=None)
    assert v["status"] == "failed" and v["error"]
    assert actions(svc, "jt_load_failed")
    with pytest.raises(WorkflowError):
        svc.journal_testing.run_tests(v["id"], ACTOR)


@pytest.mark.parametrize("kw,msg", [
    ({"period_start": "2026-04-01"}, "starts after"),
    ({"period_start": "nope"}, "dates"),
    ({"period_start": "1990-01-01"}, "10 years"),
    ({"jurisdiction": "mars"}, "jurisdiction"),
    ({"gl": ("gl.pdf", b"x")}, "isn't supported"),
    ({"gl": ("gl.csv", b"  ")}, "empty"),
    ({"client_label": " "}, "client"),
    ({"date_order": "xyz"}, "date order"),
])
def test_start_validation(svc, kw, msg):
    with pytest.raises(WorkflowError) as e:
        start_files(svc, **kw)
    assert e.value.status == 400 and msg in e.value.message


def test_oversize_upload_is_413(svc, monkeypatch):
    monkeypatch.setattr("ca_ai.journals.runs.MAX_FILE_BYTES", 10)
    with pytest.raises(WorkflowError) as e:
        start_files(svc)
    assert e.value.status == 413


def test_classes_change_validated_and_logged(svc):
    v = start_files(svc)
    accts = svc.journal_testing.accounts(v["id"])
    key = accts[0]["key"]
    out = svc.journal_testing.set_classes(v["id"], {key: "suspense"}, ACTOR)
    assert next(a for a in out if a["key"] == key)["cls"] == "suspense"
    assert actions(svc, "jt_classes_changed")[0]["details"]["changes"][key]["to"] == "suspense"
    with pytest.raises(WorkflowError):
        svc.journal_testing.set_classes(v["id"], {key: "banana"}, ACTOR)
    with pytest.raises(WorkflowError) as e:
        svc.journal_testing.set_classes(v["id"], {"nope": "cash"}, ACTOR)
    assert e.value.status == 400


def test_params_change_validated_and_logged(svc):
    v = start_files(svc)
    out = svc.journal_testing.set_params(v["id"], {"round_amount_base": 500}, ACTOR) if "round_amount_base" in v["params"] else v
    name = next(n for n in v["params"] if isinstance(v["params"][n], int) and not isinstance(v["params"][n], bool))
    new = v["params"][name] + 1
    out = svc.journal_testing.set_params(v["id"], {name: new}, ACTOR)
    assert out["params"][name] == new and actions(svc, "jt_params_changed")
    with pytest.raises(WorkflowError):
        svc.journal_testing.set_params(v["id"], {"no_such_param": 1}, ACTOR)
    assert "_load" not in out["params"]


def test_unknown_run_is_404(svc):
    with pytest.raises(WorkflowError) as e:
        svc.journal_testing.view(999)
    assert e.value.status == 404


def test_live_sources_off_by_default(svc):
    c = svc.create_company("Northgate Trading Ltd", "CA AI LAB") if hasattr(svc, "create_company") else None
    if c is None:
        pytest.skip("no company helper")
    cid = c["id"] if isinstance(c, dict) else c.id
    with pytest.raises(WorkflowError) as e:
        svc.journal_testing.start_from_books(cid, "tally", "2025-04-01", "2026-03-31", "uk", ACTOR)
    assert e.value.status == 409


def test_stale_loading_run_is_failed_on_restart(svc):
    v = svc.journal_testing.start_from_files(
        company_id=None, client_label="X Ltd", period_start="2025-04-01", period_end="2026-03-31", jurisdiction="uk",
        gl=("gl.csv", small_csv()), tb=None, column_map=None, date_order="ymd", allow_duplicate=False, actor=ACTOR)
    assert v["status"] == "loading"
    svc.journal_testing.repo.update_run(v["id"], explain_status="running")
    svc.journal_testing.mark_stale()
    v = svc.journal_testing.view(v["id"])
    assert v["status"] == "failed" and "closed while loading" in v["error"]
    assert v["explain"]["status"] == "idle"


def test_explain_requires_tested_run_and_model(svc):
    v = start_files(svc)
    with pytest.raises(WorkflowError) as e:
        svc.journal_testing.start_explain(v["id"], ACTOR)
    assert e.value.status == 409
    svc.journal_testing.run_tests(v["id"], ACTOR)
    with pytest.raises(WorkflowError) as e:
        svc.journal_testing.start_explain(v["id"], ACTOR)
    assert e.value.status == 503
    with pytest.raises(WorkflowError):
        svc.journal_testing.start_explain(v["id"], ACTOR, limit=0)


def test_catalogue_and_presets(svc):
    assert [t["id"] for t in svc.journal_testing.catalogue()] == [t.id for t in rules.TESTS]
    assert "uk" in svc.journal_testing.presets()


def test_exceptions_paging_and_gap_text(svc):
    v = svc.journal_testing.start_sample("main", ACTOR)
    allx = svc.journal_testing.exceptions(v["id"])
    assert allx["total"] > 0
    page = svc.journal_testing.exceptions(v["id"], offset=0, limit=3)
    assert len(page["rows"]) == min(3, allx["total"])
    jt16 = svc.journal_testing.exceptions(v["id"], "JT16")
    assert all(r["explanation"]["reason"] for r in jt16["rows"])
    with pytest.raises(WorkflowError) as e:
        svc.journal_testing.exceptions(v["id"], "JT99")
    assert e.value.status == 404
    flagged = next(r for r in allx["rows"] if r["journal_key"])
    j = svc.journal_testing.journal(v["id"], flagged["journal_key"])
    assert j["lines"] and j["flagged_by"]
