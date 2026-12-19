"""The synthetic pack: the generator is deterministic and the rules reproduce expected_results.json exactly."""
import hashlib
import importlib.util
import json
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest

from ca_ai.journals import rules, validation
from ca_ai.journals.completeness import check_completeness
from ca_ai.journals.model import Dataset
from ca_ai.journals.sources import ledger_file as lf

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("make_validation_pack", ROOT / "scripts" / "make_validation_pack.py")
gen = importlib.util.module_from_spec(spec)
spec.loader.exec_module(gen)


def test_generator_is_byte_identical_to_the_committed_files(tmp_path):
    hashes = gen.generate(tmp_path)
    assert set(hashes) == {"README.md", "northgate_gl_SYNTHETIC.csv", "northgate_tb_SYNTHETIC.csv",
                           "northgate_gl_incomplete_SYNTHETIC.csv", "northgate_gl_unbalanced_SYNTHETIC.csv",
                           "expected_results.json"}
    for name, digest in hashes.items():
        committed = (validation.SAMPLE_DIR / name).read_bytes()
        assert hashlib.sha256(committed).hexdigest() == digest, name


def test_every_file_carries_the_synthetic_banner():
    for p in validation.SAMPLE_DIR.glob("northgate_*_SYNTHETIC.csv"):
        assert p.read_text(encoding="utf-8").startswith("# SYNTHETIC SAMPLE DATA: Northgate Trading Ltd and every name")
    assert "SYNTHETIC" in (validation.SAMPLE_DIR / "README.md").read_text(encoding="utf-8")
    assert "fictitious" in json.loads((validation.SAMPLE_DIR / "expected_results.json").read_text())["synthetic"]


def load(variant):
    gl_name, gl, tb_name, tb = validation.sample_files(variant)
    start, end = validation.sample_period()
    return lf.load_dataset_from_files(gl, gl_name, tb, tb_name, period_start=start, period_end=end, jurisdiction="uk",
                                      tz="Europe/London", currency="GBP", source="sample")


def evaluate(variant, override=False):
    ds = load(variant)
    comp = check_completeness(ds)
    diffs = {r.account: f"{r.diff:.2f}" for r in comp.accounts if not r.ties}
    tests = None
    by = ds.by_key()
    if comp.status == "complete" or override:
        params = {**rules.default_params("uk", ds.period_start, ds.period_end), **validation.sample_params()}
        tests = {}
        for r in rules.run_tests(ds, params):
            tests[r.id] = {"status": r.status, "population_count": r.population_count,
                           "exceptions": [{"number": by[e.journal_key].number if e.journal_key else "",
                                           "subject": e.subject, "journal_key": e.journal_key, "facts": e.facts}
                                          for e in r.exceptions]}
    counts = {"journals": len(ds.journals), "outside_period": ds.outside_period, "rejected_rows": ds.rejected_total}
    return validation.check_run(variant, {**comp.summary()}, diffs, counts, tests), ds, comp


@pytest.mark.parametrize("variant,override", [("main", False), ("incomplete", False), ("unbalanced", True)])
def test_variant_matches_expected_results_exactly(variant, override):
    result, ds, comp = evaluate(variant, override)
    bad = [i for i in result["items"] if not i["ok"]]
    assert result["passed"] and not bad, bad


def test_main_pack_shape():
    ds = load("main")
    assert len(ds.journals) == 661 and ds.rejected_total == 0 and ds.outside_period == 0
    c = check_completeness(ds)
    assert c.status == "complete" and c.accounts_differ == 0 and c.accounts_total == 18
    assert ds.capabilities == {"entry_date": "yes", "users": "yes", "document_date": "yes", "manual_flag": "yes",
                               "voucher_flags": "no", "account_classes": "yes"}
    assert all(a.cls_source == "source" for a in ds.accounts.values())


def test_incomplete_variant_numbers():
    ds = load("incomplete")
    c = check_completeness(ds)
    assert len(ds.journals) == 660 and c.status == "not_complete" and c.accounts_differ == 2
    diffs = {r.account: r.diff for r in c.accounts if not r.ties}
    assert diffs == {"6000": Decimal("2405.55"), "2300": Decimal("-2405.55")}


def test_unbalanced_variant_numbers_and_jt01_facts():
    result, ds, c = evaluate("unbalanced", True)
    assert c.journals_unbalanced == 1 and {r.account: r.diff for r in c.accounts if not r.ties} == {"2300": Decimal("-0.06")}
    assert any("debits exceed credits by 0.06" in r for r in c.reasons)


def test_background_journals_are_never_flagged():
    ds = load("main")
    params = {**rules.default_params("uk", ds.period_start, ds.period_end), **validation.sample_params()}
    planted = {"JNL-00" + str(n) for n in range(13, 26)} | {"PI-0151", "PI-0152", "PI-0153", "SI-0181", "SI-0182", "SI-0184"}
    by = {j.key: j for j in ds.journals}
    for r in rules.run_tests(ds, params):
        for e in r.exceptions:
            if e.journal_key:
                assert by[e.journal_key].number in planted, (r.id, e.subject)


def test_validation_detects_a_wrong_result():
    result, _, _ = evaluate("main")
    assert result["passed"]
    wrong = validation.check_run("main", {"status": "complete", "journals_unbalanced": 0, "reasons": []}, {},
                                 {"journals": 661, "outside_period": 0, "rejected_rows": 0},
                                 {"JT01": {"status": "run", "population_count": 661,
                                           "exceptions": [{"number": "X", "subject": "X", "facts": {}}]}})
    assert not wrong["passed"] and any(not i["ok"] and i["what"] == "JT01 exceptions" for i in wrong["items"])
