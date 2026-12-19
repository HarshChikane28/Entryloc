"""The synthetic reconciliation samples: reproducible, and the answers known in advance come out."""
from __future__ import annotations

import importlib.util
import io
import json
from pathlib import Path

import openpyxl
import pytest
from fastapi.testclient import TestClient

from ca_ai.api import create_app
from ca_ai.recon.validation import expected_results
from conftest import signed_in

ROOT = Path(__file__).resolve().parents[1]
SAMPLES = ROOT / "src" / "ca_ai" / "samples" / "reconciliation"


def _generator():
    spec = importlib.util.spec_from_file_location("make_recon_samples", ROOT / "scripts" / "make_recon_samples.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _cells(data: bytes):
    wb = openpyxl.load_workbook(io.BytesIO(data), data_only=True)
    return [(ws.title, [list(r) for r in ws.iter_rows(values_only=True)]) for ws in wb.worksheets]


def test_committed_samples_are_what_the_generator_makes(tmp_path):
    _generator().generate(tmp_path)
    names = sorted(p.name for p in SAMPLES.iterdir())
    assert names == sorted(p.name for p in tmp_path.iterdir())
    for n in names:
        a, b = (SAMPLES / n).read_bytes(), (tmp_path / n).read_bytes()
        assert (_cells(a) == _cells(b)) if n.endswith(".xlsx") else a == b, n


def test_every_sample_file_says_it_is_synthetic():
    for p in SAMPLES.iterdir():
        assert "SYNTHETIC" in p.name or p.name in ("README.md", "expected_results.json"), p.name
    assert "fictitious" in (SAMPLES / "README.md").read_text(encoding="utf-8")
    assert "SYNTHETIC" in (SAMPLES / "northgate_vat_q4_gl_SYNTHETIC.csv").read_text(encoding="utf-8").splitlines()[0]


def test_expected_counts_add_up():
    e = expected_results()["india"]
    assert sum(e["counts"].values()) == 14  # 13 cases, the duplicate case is two documents
    assert e["itc_at_risk"] == "9360.00"


@pytest.fixture
def client(make_service):
    return signed_in(TestClient(create_app(make_service())))


@pytest.mark.parametrize("kind", ["gst", "vat"])
def test_sample_runs_pass_their_own_validation(client, kind):
    r = client.post("/reconciliations/sample", json={"kind": kind})
    assert r.status_code == 201 and r.json()["status"] == "done" and r.json()["is_sample"]
    v = client.get(f"/reconciliations/{r.json()['id']}/validation").json()
    assert v["passed"], [i for i in v["items"] if not i["ok"]]
    assert v["matched"] == v["total"] > 10


def test_validation_notices_when_a_result_changes(client):
    rid = client.post("/reconciliations/sample", json={"kind": "gst"}).json()["id"]
    items = client.get(f"/reconciliations/{rid}/items", params={"bucket": "PROBABLE_MATCH"}).json()["rows"]
    client.post(f"/reconciliations/{rid}/items/{items[0]['item_no']}/decision", json={"decision": "confirm", "reviewer": "Jane Smith"})
    assert not client.get(f"/reconciliations/{rid}/validation").json()["passed"]


def test_sample_report_is_a_real_workbook_with_synthetic_banner(client):
    rid = client.post("/reconciliations/sample", json={"kind": "gst"}).json()["id"]
    wb = openpyxl.load_workbook(io.BytesIO(client.get(f"/reconciliations/{rid}/report.xlsx").content))
    assert "Cover" in wb.sheetnames and "Probable matches" in wb.sheetnames
    assert all("SYNTHETIC" in str(ws["A1"].value) for ws in wb.worksheets)


def test_the_two_boxes_files_hold_the_same_return():
    from ca_ai.recon import uk_vat
    a = uk_vat.parse_boxes((SAMPLES / "northgate_vat_q4_boxes_SYNTHETIC.csv").read_bytes())
    b = uk_vat.parse_boxes((SAMPLES / "northgate_vat_q4_boxes_mtd_SYNTHETIC.json").read_bytes())
    assert a.boxes == b.boxes
    json.loads((SAMPLES / "expected_results.json").read_text(encoding="utf-8"))
