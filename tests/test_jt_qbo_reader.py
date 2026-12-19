"""Reading a QuickBooks Online company for audit mode, GET only, against hand-made (synthetic) report fixtures."""
from __future__ import annotations

import copy
import json
import urllib.parse
from datetime import date
from pathlib import Path
from types import SimpleNamespace

import pytest

from ca_ai import quickbooks as qb
from ca_ai.journals.completeness import check_completeness
from ca_ai.journals.model import JournalFileError
from ca_ai.journals.sources.guards import ReadOnlyQuickBooks, ReadOnlyViolation
from ca_ai.journals.sources.qbo_reader import QboJournalReader, base_type_for, flatten_report
from ca_ai.service import WorkflowError

FIX = Path(__file__).parent / "fixtures"


def fx(name):
    return json.loads((FIX / f"qbo_{name}_SYNTHETIC.json").read_text(encoding="utf-8"))


class FakeIntuit:
    def __init__(self):
        self.calls: list[tuple[str, str]] = []
        self.transactionlist = fx("transactionlist")
        self.journalreport = fx("journalreport")
        self.tl_status = 200

    @staticmethod
    def _within(report, q):
        """Like QuickBooks: only the transactions dated inside the asked-for dates."""
        lo, hi = q["start_date"][0], q["end_date"][0]
        out = copy.deepcopy(report)

        def first_date(row):
            if row.get("type") == "Data":
                return row["ColData"][0]["value"]
            rows = row.get("Rows", {}).get("Row", [])
            return rows[0]["ColData"][0]["value"] if rows else ""
        out["Rows"]["Row"] = [r for r in out["Rows"]["Row"] if r.get("group") == "GrandTotal" or lo <= first_date(r) <= hi]
        return out

    def __call__(self, method, url, headers, body):
        qb.require_intuit(url)
        parsed = urllib.parse.urlparse(url)
        self.calls.append((method, parsed.path.split("/v3/company/")[1].split("/", 1)[1]))
        path = self.calls[-1][1]
        q = urllib.parse.parse_qs(parsed.query)
        if path.startswith("companyinfo"):
            return 200, json.dumps(fx("companyinfo")).encode()
        if path == "query":
            sql = q["query"][0]
            if "from Account" in sql:
                return 200, json.dumps({"QueryResponse": {"Account": fx("accounts")}}).encode()
            entity = sql.split("from ")[1].split()[0]
            return 200, json.dumps({"QueryResponse": {entity: fx("metadata").get(entity, [])}}).encode()
        if path == "reports/JournalReport":
            return 200, json.dumps(self._within(self.journalreport, q)).encode()
        if path == "reports/TransactionList":
            if self.tl_status != 200:
                return self.tl_status, b'{"Fault": {"Error": [{"Message": "column not available"}]}}'
            return 200, json.dumps(self._within(self.transactionlist, q)).encode()
        if path == "reports/TrialBalance":
            return 200, json.dumps(fx("trialbalance_start" if q["end_date"][0] < "2025-04-01" else "trialbalance_end")).encode()
        raise AssertionError(f"unexpected request {method} {path}")


@pytest.fixture
def intuit():
    return FakeIntuit()


def client(intuit):
    oauth = SimpleNamespace(keys=SimpleNamespace(environment="sandbox"), transport=intuit, access_token=lambda r, force_refresh=False: "t")
    return qb.QuickBooksClient(oauth, "123", transport=intuit)


def reader(intuit, start=date(2025, 4, 1), end=date(2025, 5, 31)):
    return QboJournalReader(ReadOnlyQuickBooks(client(intuit)), start, end, "Europe/London", "GBP")


def test_reads_journals_with_users_and_entry_dates(intuit):
    ds = reader(intuit).read()
    by = {j.number: j for j in ds.journals}
    assert set(by) == {"JE-1", "1001", "JE-2"}
    je1 = by["JE-1"]
    assert je1.key == "Journal Entry:11" and je1.manual is True and je1.base_type == "journal"
    assert [(ln.account, str(ln.debit), str(ln.credit)) for ln in je1.lines] == [("7", "500.00", "0.00"), ("35", "0.00", "500.00")]
    assert je1.entered_by == "Jane Smith" and je1.entry_date == date(2025, 4, 15) and je1.posting_date == date(2025, 4, 15)
    inv = by["1001"]
    assert inv.manual is False and inv.base_type == "sales" and str(inv.value) == "1200.00" and inv.modified_by == "Alan Khan"
    assert ds.capabilities["users"] == "yes" and ds.capabilities["entry_date"] == "yes"
    assert ds.capabilities["document_date"] == "no" and ds.capabilities["voucher_flags"] == "no"


def test_entry_time_is_converted_to_the_clients_timezone(intuit):
    je2 = {j.number: j for j in reader(intuit).read().journals}["JE-2"]
    assert je2.entry_date == date(2025, 6, 1)  # 23:30 UTC on 31 May is 00:30 BST on 1 June
    assert je2.posting_date == date(2025, 5, 30)


def test_accounts_classes_and_completeness(intuit):
    ds = reader(intuit).read()
    cls = {a.name: a.cls for a in ds.accounts.values()}
    assert cls["Checking"] == "cash" and cls["Rent"] == "expense" and cls["Sales"] == "revenue"
    assert cls["Ask My Accountant"] == "suspense" and cls["Accounts Receivable (A/R)"] == "receivable"
    comp = check_completeness(ds)
    assert comp.status == "complete", comp.reasons


def test_only_get_requests_are_sent(intuit):
    reader(intuit).read()
    assert intuit.calls and {m for m, _ in intuit.calls} == {"GET"}


def test_falls_back_to_each_transactions_metadata(intuit):
    intuit.tl_status = 400
    ds = reader(intuit).read()
    by = {j.number: j for j in ds.journals}
    assert ds.capabilities["users"] == "no" and by["JE-1"].entered_by is None
    assert by["JE-2"].entry_date == date(2025, 6, 1) and ds.capabilities["entry_date"] == "yes"
    assert any("user names are not available" in p for p in ds.load_problems)


def test_a_missing_create_date_column_also_falls_back(intuit):
    tl = intuit.transactionlist
    tl["Columns"]["Column"] = [c for c in tl["Columns"]["Column"] if c["MetaData"][0]["Value"] != "create_date"]
    ds = reader(intuit).read()
    assert ds.capabilities["users"] == "no"


def test_missing_report_ids_fall_back_to_number_and_date(intuit):
    for sec in intuit.journalreport["Rows"]["Row"]:
        for row in sec.get("Rows", {}).get("Row", []):
            for cell in row["ColData"]:
                cell.pop("id", None) if cell.get("value") in ("Invoice", "Journal Entry") else None
    ds = reader(intuit).read()
    assert any("no QuickBooks id" in p for p in ds.load_problems)
    assert {j.number for j in ds.journals} == {"JE-1", "1001", "JE-2"}


def test_bad_amount_rejects_the_row_and_incompletes(intuit):
    intuit.journalreport["Rows"]["Row"][0]["Rows"]["Row"][0]["ColData"][6]["value"] = "five hundred"
    ds = reader(intuit).read()
    assert ds.rejected_total == 1 and ds.rejected_rows
    assert check_completeness(ds).status == "not_complete"


def test_period_across_the_fiscal_year_end_is_409(intuit):
    with pytest.raises(JournalFileError) as e:
        reader(intuit, date(2025, 3, 1), date(2025, 5, 31)).read()
    assert e.value.status == 409
    with pytest.raises(JournalFileError):
        reader(intuit, date(2025, 3, 1), date(2025, 5, 31)).check_single_year()


def test_flatten_forwards_blank_date_and_type():
    rows = flatten_report(fx("journalreport"))
    assert len(rows) == 6 and rows[1]["txn_type"] == "Journal Entry" and rows[1]["tx_date"] == "2025-04-15"
    assert rows[1]["doc_num"] == "JE-1" and rows[2]["txn_type"] == "Invoice"


@pytest.mark.parametrize("t,base", [("Journal Entry", "journal"), ("Invoice", "sales"), ("Bill", "purchase"),
                                    ("Bill Payment (Check)", "payment"), ("Credit Memo", "credit_note"), ("Mystery", "other")])
def test_base_types(t, base):
    assert base_type_for(t) == base


def test_guard_allows_only_get_and_has_no_write_methods(intuit):
    g = ReadOnlyQuickBooks(client(intuit))
    for method in ("POST", "PUT", "DELETE", "post"):
        with pytest.raises(ReadOnlyViolation):
            g.call(method, "journalentry", {})
    with pytest.raises(ReadOnlyViolation):
        g.query("Account; DROP", "")
    assert {n for n in dir(ReadOnlyQuickBooks) if not n.startswith("_")} == {
        "call", "report", "query", "company_info", "preferences", "accounts"}
    assert intuit.calls == []


def test_through_the_service(make_service, intuit):
    svc = make_service()
    svc.quickbooks = lambda realm: client(intuit)
    svc.settings.audit_live = ("quickbooks",)
    c = svc.create_company("Northgate Trading Ltd", "Northgate Trading Ltd", software="quickbooks", quickbooks_realm="123")
    v = svc.journal_testing.start_from_books(c["id"], "quickbooks", "2025-04-01", "2025-05-31", "uk", "ca:T")
    svc.journal_testing.load(v["id"])
    v = svc.journal_testing.run_tests(v["id"], "ca:T")
    assert v["status"] == "tested" and v["counts"]["journals"] == 3 and v["completeness"]["status"] == "complete"
    assert {m for m, _ in intuit.calls} == {"GET"}
    with pytest.raises(WorkflowError) as e:
        svc.journal_testing.start_from_books(c["id"], "quickbooks", "2025-03-01", "2025-05-31", "uk", "ca:T")
    assert e.value.status == 409


def test_not_connected_is_503(make_service):
    svc = make_service()  # conftest's svc.quickbooks raises "isn't connected"
    svc.settings.audit_live = ("quickbooks",)
    c = svc.create_company("Other Ltd", "Other Ltd", software="quickbooks", quickbooks_realm="999")
    with pytest.raises(WorkflowError) as e:
        svc.journal_testing.start_from_books(c["id"], "quickbooks", "2025-04-01", "2025-05-31", "uk", "ca:T")
    assert e.value.status == 503
