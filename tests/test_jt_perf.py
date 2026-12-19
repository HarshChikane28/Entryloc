"""A large population stays usable: 50,000 journals (150,000 lines) tested, stored and read back in well under 30 seconds."""
from __future__ import annotations

import time
from datetime import timedelta
from decimal import Decimal

import pytest

from ca_ai.journals import rules
from ca_ai.journals.completeness import check_completeness
from ca_ai.journals.fingerprint import input_fingerprint
from ca_ai.journals.repo import JtRepo
from jt_helpers import PE, PS, ds, jr, tb_for

N = 50_000
LIMIT_SECONDS = 30


def big():
    users = [f"user{i}" for i in range(20)]
    journals = []
    for i in range(N):
        d = PS + timedelta(days=i % 365)
        amt = Decimal(100 + (i * 37) % 9000) / 100 + 1
        journals.append(jr(f"J{i}", d, [("6100", f"{amt:.2f}"), ("6300", "1.00"), ("1000", f"-{amt + 1:.2f}")],
                           number=f"JNL-{i + 1:06d}", by=users[i % 20], narration=f"Accrual {i}", entry=d, doc=d))
    return journals


@pytest.mark.slow
def test_fifty_thousand_journals_end_to_end(make_service):
    t0 = time.perf_counter()
    journals = big()
    data = ds(journals, tb=tb_for(journals))
    comp = check_completeness(data)
    assert comp.status == "complete"
    results = rules.run_tests(data, {**rules.default_params("uk", PS, PE), "large_amount": "9000"})
    assert len(results) == 18
    input_fingerprint(data)
    built = time.perf_counter() - t0

    svc = make_service()
    repo = JtRepo(svc.store)
    rid = repo.create_run(company_id=None, client_label="Perf Ltd", source="file", source_label="perf", tb_source="file",
                          period_start=PS.isoformat(), period_end=PE.isoformat(), jurisdiction="uk", status="loaded",
                          rules_version=rules.RULES_VERSION, engine_version="t", created_by="t")
    repo.save_dataset(rid, data, comp)
    back = repo.load_dataset(rid)
    assert len(back.journals) == N and sum(len(j.lines) for j in back.journals) == 3 * N
    elapsed = time.perf_counter() - t0
    print(f"perf: build+test {built:.1f}s, with storage {elapsed:.1f}s")
    assert elapsed < LIMIT_SECONDS
