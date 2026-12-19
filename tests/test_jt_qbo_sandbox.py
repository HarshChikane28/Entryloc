"""Audit mode on QuickBooks' own recorded answers.

The fixtures named *_SANDBOX.json are real answers from Intuit's sandbox company "Sandbox Company GB" (Intuit's synthetic
sample data, not client data), recorded by scripts/probe_qbo_audit.py for 2026-01-01..2026-12-18. The probe did not capture
the account list, so qbo_accounts_SANDBOX.json was built from the account ids and names the recorded reports use, with
account types assigned by hand. Everything runs through a fake transport: nothing is sent to Intuit.
"""
from __future__ import annotations

import copy
import io
import json
import urllib.parse
from datetime import date
from pathlib import Path
from types import SimpleNamespace

import pytest

from ca_ai import quickbooks as qb
from ca_ai.journals import rules
from ca_ai.journals.completeness import check_completeness
from ca_ai.journals.sources.guards import ReadOnlyQuickBooks
from ca_ai.journals.sources.qbo_reader import QboJournalReader, column_keys, flatten_report

FIX = Path(__file__).parent / "fixtures"
START, END = date(2026, 1, 1), date(2026, 12, 18)
ACTOR = "ca:CA Tester"


def fx(name):
    return json.loads((FIX / f"qbo_{name}_SANDBOX.json").read_text(encoding="utf-8"))


def _within(report, lo, hi):
    """Like QuickBooks: only the transactions dated inside the asked-for dates (a transaction starts at a row that names
    its type; the rows after it, dated 0-00-00, belong to it)."""
    out = copy.deepcopy(report)
    keep, current = [], True
    for row in out["Rows"]["Row"]:
        cd = row.get("ColData")
        if cd is None:
            keep.append(row)
            continue
        if cd[1]["value"]:
            current = lo <= cd[0]["value"] <= hi
        if current:
            keep.append(row)
    out["Rows"]["Row"] = keep
    return out


class SandboxIntuit:
    def __init__(self):
        self.calls = []
        self.company = fx("companyinfo")

    def __call__(self, method, url, headers, body):
        qb.require_intuit(url)
        parsed = urllib.parse.urlparse(url)
        path = parsed.path.split("/v3/company/")[1].split("/", 1)[1]
        self.calls.append((method, path))
        q = urllib.parse.parse_qs(parsed.query)
        if path.startswith("companyinfo"):
            return 200, json.dumps({"CompanyInfo": self.company}).encode()
        if path == "query":
            sql = q["query"][0]
            if "from Account" in sql:
                return 200, json.dumps({"QueryResponse": {"Account": fx("accounts")}}).encode()
            return 200, json.dumps({"QueryResponse": {}}).encode()
        lo, hi = q["start_date"][0], q["end_date"][0]
        if path == "reports/JournalReport":
            return 200, json.dumps(_within(fx("journalreport"), lo, hi)).encode()
        if path == "reports/TransactionList":
            return 200, json.dumps(_within(fx("transactionlist"), lo, hi)).encode()
        if path == "reports/TrialBalance":
            return 200, json.dumps(fx("trialbalance_start" if hi < "2026-01-02" else "trialbalance_end")).encode()
        raise AssertionError(f"unexpected request {method} {path}")


@pytest.fixture
def intuit():
    return SandboxIntuit()


def client(intuit):
    oauth = SimpleNamespace(keys=SimpleNamespace(environment="sandbox"), transport=intuit, access_token=lambda r, force_refresh=False: "t")
    return qb.QuickBooksClient(oauth, "123", transport=intuit)


def read(intuit, start=START, end=END):
    return QboJournalReader(ReadOnlyQuickBooks(client(intuit)), start, end, "Europe/London", "GBP").read()


def test_the_recorded_journal_report_has_the_columns_the_reader_expects():
    r = fx("journalreport")
    assert column_keys(r) == ["tx_date", "txn_type", "doc_num", "name", "memo", "acct_num_with_extn", "account_name",
                              "debt_home_amt", "credit_home_amt"]
    rows = flatten_report(r)
    assert all(v["tx_date"] and v["txn_type"] for v in rows if v.get("account_name"))  # dates and types are filled forward
    assert column_keys(fx("transactionlist"))[:3] == ["tx_date", "txn_type", "doc_num"]


def test_all_recorded_transactions_become_balanced_journals(intuit):
    ds = read(intuit)
    assert len(ds.journals) == 145 and ds.rejected_total == 0
    assert all(j.balanced for j in ds.journals)
    assert ds.capabilities["users"] == "yes" and ds.capabilities["entry_date"] == "yes"
    assert {j.jtype for j in ds.journals} >= {"Journal Entry", "Invoice", "Bill", "Cheque"}
    assert sum(1 for j in ds.journals if j.manual) == 36
    assert {m for m, _ in intuit.calls} == {"GET"}


def test_completeness_on_the_real_sandbox_data(intuit):
    comp = check_completeness(read(intuit))
    assert comp.status == "complete", (comp.reasons, comp.accounts_differ)


def test_the_whole_flow_on_recorded_answers(make_service, intuit):
    import openpyxl
    svc = make_service()
    svc.quickbooks = lambda realm: client(intuit)
    svc.settings.audit_live = ("quickbooks",)
    c = svc.create_company("Sandbox Company GB", "Sandbox Company GB", software="quickbooks", quickbooks_realm="123")
    jt = svc.journal_testing
    v = jt.start_from_books(c["id"], "quickbooks", "2026-01-01", "2026-12-18", "uk", ACTOR)
    jt.load(v["id"])
    v = jt.view(v["id"])
    assert v["status"] == "loaded" and v["completeness"]["status"] == "complete", v["completeness"]
    v = jt.run_tests(v["id"], ACTOR)
    assert v["status"] == "tested" and len(v["tests"]) == 18
    assert all(t["status"] in ("run", "not_applicable", "needs_parameter") for t in v["tests"])
    assert sum(1 for t in v["tests"] if t["status"] == "run") >= 10
    wb = openpyxl.load_workbook(io.BytesIO(jt.workpaper(v["id"], ACTOR)))
    assert wb.sheetnames[0] == "Cover" and "JT18" in wb.sheetnames
    assert all(isinstance(rules.BY_ID[t["id"]].name, str) for t in v["tests"])
