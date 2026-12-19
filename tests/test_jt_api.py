"""Audit mode over HTTP: routes, the sign-in rule, access keys refused, uploads, and what the activity log records."""
from __future__ import annotations

import json
import time

import pytest
from fastapi.testclient import TestClient

from ca_ai.api import create_app
from conftest import signed_in

GL = ("Date,Journal No,Account,Debit,Credit,Description,Posted By\n"
      "2025-04-10,J1,Rent,500.00,,Rent,jsmith\n2025-04-10,J1,Bank,,500.00,Rent,jsmith\n").encode()
TB = b"Account,Opening,Closing\nRent,0.00,500.00\nBank,0.00,-500.00\n"
PERIOD = {"period_start": "2025-04-01", "period_end": "2026-03-31", "jurisdiction": "uk", "date_order": "ymd",
          "client_label": "Northgate Trading Ltd"}


@pytest.fixture
def client(make_service):
    return signed_in(TestClient(create_app(make_service())))


def upload(client, gl=GL, tb=TB, **extra):
    files = {"gl_file": ("gl.csv", gl, "text/csv")}
    if tb is not None:
        files["tb_file"] = ("tb.csv", tb, "text/csv")
    return client.post("/journal-testing/runs/upload", data={**PERIOD, **extra}, files=files)


def test_requires_sign_in(make_service):
    c = TestClient(create_app(make_service()))
    assert c.get("/journal-testing/tests").status_code == 401
    assert c.post("/journal-testing/sample", json={"variant": "main"}).status_code == 401


def test_access_keys_are_refused_even_to_read(client):
    key = client.post("/users/me/keys", json={"name": "Laptop"}).json()["key"]
    k = TestClient(client.app)
    k.headers["Authorization"] = f"Bearer {key}"
    for path in ("/journal-testing/tests", "/journal-testing/runs", "/journal-testing/runs/1", "/reconciliations"):
        r = k.get(path)
        assert r.status_code == 403 and "Entryloc app only" in r.json()["detail"], path
    assert k.post("/journal-testing/sample", json={"variant": "main"}).status_code == 403
    assert k.get("/companies").status_code == 200  # reading elsewhere still works


def test_catalogue_presets_sources(client):
    tests = client.get("/journal-testing/tests").json()
    assert len(tests) == 18 and tests[0]["id"] == "JT01" and tests[0]["rules_version"]
    presets = client.get("/journal-testing/presets").json()
    assert set(presets) >= {"uk", "india", "other"} and presets["uk"]["timezone"] == "Europe/London"
    assert client.get("/journal-testing/sources").json() == {"file": True, "tally": False, "quickbooks": True}


def test_upload_run_flow(client):
    r = upload(client)
    assert r.status_code == 202, r.text
    rid = r.json()["id"]
    run = client.get(f"/journal-testing/runs/{rid}").json()  # background task has finished by the time TestClient returns
    assert run["status"] == "loaded" and run["completeness"]["status"] == "complete"
    accts = client.get(f"/journal-testing/runs/{rid}/accounts").json()
    assert {a["name"] for a in accts} == {"Rent", "Bank"}
    comp = client.get(f"/journal-testing/runs/{rid}/completeness").json()
    assert comp["summary"]["status"] == "complete" and all(a["ties"] for a in comp["accounts"])
    key = accts[0]["key"]
    r = client.put(f"/journal-testing/runs/{rid}/accounts", json={"classes": {key: "suspense"}, "reviewer": "someone else"})
    assert r.status_code == 200
    log = client.get("/audit?limit=1000").json()
    changed = [e for e in log if e["action"] == "jt_classes_changed"][0]
    assert changed["actor"] == "ca:CA Tester"  # the signed-in user, not the request's reviewer
    r = client.post(f"/journal-testing/runs/{rid}/test", json={})
    assert r.status_code == 200 and r.json()["status"] == "tested"
    ex = client.get(f"/journal-testing/runs/{rid}/exceptions", params={"limit": 5}).json()
    assert "total" in ex and "rows" in ex
    assert client.get("/audit/verify").json()["ok"]


def test_gate_returns_409_with_reasons(client):
    gl = GL + b"2025-04-11,J2,Rent,10.00,,x,jsmith\n"
    rid = upload(client, gl=gl).json()["id"]
    r = client.post(f"/journal-testing/runs/{rid}/test", json={})
    assert r.status_code == 409 and r.json()["problems"]
    r = client.post(f"/journal-testing/runs/{rid}/test", json={"override_reason": "known client error, see email"})
    assert r.status_code == 200 and r.json()["override"]["reason"].startswith("known client")


def test_sample_and_validation_and_workpaper_missing_is_handled(client):
    r = client.post("/journal-testing/sample", json={"variant": "main"})
    assert r.status_code == 201 and r.json()["is_sample"]
    rid = r.json()["id"]
    v = client.get(f"/journal-testing/runs/{rid}/validation").json()
    assert v["passed"] and v["variant"] == "main"
    assert client.post("/journal-testing/sample", json={"variant": "nope"}).status_code == 400
    runs = client.get("/journal-testing/runs").json()
    assert runs[0]["id"] == rid and runs[0]["is_sample"]
    first = client.get(f"/journal-testing/runs/{rid}/exceptions", params={"test_id": "JT01"}).json()
    assert first["total"] >= 0
    assert client.get(f"/journal-testing/runs/{rid}/exceptions", params={"test_id": "ZZ"}).status_code == 404
    assert client.get(f"/journal-testing/runs/{rid}/exceptions", params={"limit": 0}).status_code == 422


def test_validation_only_for_samples(client):
    rid = upload(client).json()["id"]
    assert client.get(f"/journal-testing/runs/{rid}/validation").status_code == 404


def test_unknown_run_and_journal(client):
    assert client.get("/journal-testing/runs/999").status_code == 404
    rid = client.post("/journal-testing/sample", json={"variant": "main"}).json()["id"]
    assert client.get(f"/journal-testing/runs/{rid}/journals/nothing:here").status_code == 404


def test_upload_errors(client):
    r = upload(client, gl=b"")
    assert r.status_code == 400
    r = client.post("/journal-testing/runs/upload", data=PERIOD, files={"gl_file": ("gl.pdf", b"x", "application/pdf")})
    assert r.status_code == 400 and "isn't supported" in r.json()["detail"]
    r = upload(client, column_map="{not json")
    assert r.status_code == 400
    r = upload(client, column_map="[1]")
    assert r.status_code == 400
    r = client.post("/journal-testing/runs/upload", data={**PERIOD, "period_end": "2024-01-01"}, files={"gl_file": ("gl.csv", GL)})
    assert r.status_code == 400
    r = client.post("/journal-testing/runs/upload", data={k: v for k, v in PERIOD.items() if k != "period_end"},
                    files={"gl_file": ("gl.csv", GL)})
    assert r.status_code == 422


def test_oversize_upload_is_413(client, monkeypatch):
    monkeypatch.setattr("ca_ai.api_journals.MAX_FILE_BYTES", 50)
    assert upload(client).status_code == 413


def test_duplicate_upload_409(client):
    assert upload(client).status_code == 202
    r = upload(client)
    assert r.status_code == 409
    assert upload(client, allow_duplicate="true").status_code == 202


def test_preview(client):
    r = client.post("/journal-testing/preview", files={"gl_file": ("gl.csv", GL)}, data={"date_order": "ymd"})
    assert r.status_code == 200
    body = r.json()
    assert "columns" in body and "sample_rows" in body
    r = client.post("/journal-testing/preview", files={"gl_file": ("gl.csv", b"a,b\n1,2\n")})
    assert r.status_code == 400


def test_explain_without_model_is_503_and_params_roundtrip(client):
    rid = upload(client).json()["id"]
    client.post(f"/journal-testing/runs/{rid}/test", json={})
    assert client.post(f"/journal-testing/runs/{rid}/explain", json={}).status_code == 503
    run = client.get(f"/journal-testing/runs/{rid}").json()
    name = next(n for n, v in run["params"].items() if isinstance(v, int) and not isinstance(v, bool))
    r = client.put(f"/journal-testing/runs/{rid}/parameters", json={"params": {name: run["params"][name] + 1}})
    assert r.status_code == 200 and r.json()["params"][name] == run["params"][name] + 1
    assert client.put(f"/journal-testing/runs/{rid}/parameters", json={"params": {"bogus": 1}}).status_code == 400


def test_books_run_refused_when_not_enabled(client):
    c = client.post("/companies", json={"name": "Northgate Trading Ltd", "software": "tally"})
    assert c.status_code == 201
    r = client.post("/journal-testing/runs", json={"company_id": c.json()["id"], "source": "tally", **{
        k: PERIOD[k] for k in ("period_start", "period_end", "jurisdiction")}})
    assert r.status_code == 409 and "isn't switched on" in r.json()["detail"]
    r = client.post("/journal-testing/runs", json={"company_id": c.json()["id"], "source": "quickbooks", **{
        k: PERIOD[k] for k in ("period_start", "period_end", "jurisdiction")}})
    assert r.status_code == 409
