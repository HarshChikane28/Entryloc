"""Reading a TallyPrime company for audit mode: read only, month by month, against a fake Tally on this PC."""
from __future__ import annotations

from datetime import date
from pathlib import Path

import pytest

from ca_ai.journals.completeness import check_completeness
from ca_ai.journals.model import JournalFileError
from ca_ai.journals.sources.guards import ReadOnlyTally, ReadOnlyViolation
from ca_ai.journals.sources.tally_reader import TallyJournalReader, month_chunks
from ca_ai.service import WorkflowError
from ca_ai.tally import TallyClient

XML = (Path(__file__).parent / "fixtures" / "tally_daybook_SYNTHETIC.xml").read_text(encoding="utf-8")
COMPANY = "Northgate Trading Ltd"
START, END = date(2025, 4, 1), date(2026, 3, 31)

BOOKS = {
    "company": COMPANY, "starting_from": "20250401", "vouchers_xml": XML,
    "non_accounting": ("Memorandum", "Stock Journal"),
    "groups": {"Rent Group": "Indirect Expenses", "Indirect Expenses": "Primary", "Sundry Debtors": "Primary"},
    "vtypes": {"Month End Adjustment": "Journal", "Journal": "", "Memorandum": "", "Stock Journal": "Stock Journal"},
    "ledgers": [("Bank", "Bank Accounts", -5000), ("Share Capital", "Capital Account", 5000), ("Rent", "Rent Group", 0),
                ("Trade Debtors", "Sundry Debtors", 0), ("Trade Creditors", "Sundry Creditors", 0), ("Sales", "Sales Accounts", 0),
                ("VAT Control", "Duties & Taxes", 0), ("Purchases", "Purchase Accounts", 0), ("Suspense", "Suspense A/c", 0),
                ("Profit & Loss A/c", "Primary", 0)],
    "hide": (),
}


def books(**over):
    return {**BOOKS, **over}


@pytest.fixture
def tally(fake_tally):
    fake_tally.audit_books = books()
    fake_tally.loaded_companies = [COMPANY]
    return fake_tally


def reader(server, start=START, end=END, **kw):
    return TallyJournalReader(ReadOnlyTally(TallyClient(server.url)), COMPANY, start, end, "Europe/London", "GBP", **kw)


def test_month_chunks():
    assert month_chunks(date(2025, 4, 15), date(2025, 6, 10)) == [
        (date(2025, 4, 15), date(2025, 4, 30)), (date(2025, 5, 1), date(2025, 5, 31)), (date(2025, 6, 1), date(2025, 6, 10))]
    assert len(month_chunks(START, END)) == 12


def test_reads_vouchers_and_accounts(tally):
    ds = reader(tally).read()
    by = ds.by_key()
    assert set(by) == {"masterid:101", "masterid:102", "masterid:104", "masterid:105", "masterid:106", "masterid:108"}
    jnl = by["masterid:101"]
    assert jnl.manual is True and jnl.base_type == "journal" and jnl.number == "JNL-1" and jnl.entered_by == "jsmith"
    assert jnl.modified_by == "akhan" and jnl.posting_date == date(2025, 4, 15) and str(jnl.value) == "500.00"
    assert jnl.entry_date is None and ds.capabilities["entry_date"] == "no"
    sales = by["masterid:102"]
    assert sales.base_type == "sales" and sales.manual is False and sales.document_ref == "PO-77"
    assert sales.document_date == date(2025, 4, 30) and len(sales.lines) == 3 and sales.balanced
    assert by["masterid:104"].flags == {"cancelled"} and by["masterid:104"].lines == []
    assert by["masterid:105"].flags == {"optional"}
    assert by["masterid:108"].base_type == "journal" and by["masterid:108"].jtype == "Month End Adjustment"
    assert ds.capabilities["manual_flag"] == "yes" and ds.capabilities["users"] in ("yes", "partial")


def test_non_accounting_vouchers_are_left_out_and_said_so(tally):
    ds = reader(tally).read()
    assert "masterid:103" not in ds.by_key() and "masterid:107" not in ds.by_key()
    text = " ".join(ds.load_problems)
    assert "Memorandum" in text and "Stock Journal" in text


def test_inventory_allocations_do_not_double_count(tally):
    ds = reader(tally).read()
    pi = ds.by_key()["masterid:106"]
    assert len(pi.lines) == 2 and pi.balanced
    assert any("allocations" in p for p in ds.load_problems)


def test_account_classes_come_from_group_parents(tally):
    ds = reader(tally).read()
    cls = {a.name: a.cls for a in ds.accounts.values()}
    assert cls["Rent"] == "expense" and cls["Bank"] == "cash" and cls["Trade Debtors"] == "receivable"
    assert cls["Suspense"] == "suspense" and cls["VAT Control"] == "tax" and cls["Share Capital"] == "equity"
    assert all(a.cls_source == "source" for a in ds.accounts.values())


def test_books_complete_and_tie(tally):
    ds = reader(tally).read()
    comp = check_completeness(ds)
    assert comp.status == "complete", comp.reasons
    assert comp.accounts_differ == 0


def test_a_voucher_missing_from_the_day_book_makes_it_not_complete(fake_tally):
    fake_tally.audit_books = books(hide=("102",))
    ds = reader(fake_tally).read()
    comp = check_completeness(ds)
    assert comp.status == "not_complete" and comp.accounts_differ >= 3


def test_only_export_requests_are_sent_one_day_book_per_month(tally):
    reader(tally).read()
    assert tally.requests
    for body in tally.requests:
        assert "<TALLYREQUEST>Export" in body
        for bad in ("Import Data", "IMPORTDATA", "ACTION=", "<TALLYMESSAGE"):
            assert bad not in body
    assert sum("<REPORTNAME>Day Book</REPORTNAME>" in b for b in tally.requests) == 12


def test_period_across_the_financial_year_end_is_refused(tally):
    with pytest.raises(JournalFileError) as e:
        reader(tally, date(2025, 12, 1), date(2026, 5, 31)).read()
    assert e.value.status == 409 and "financial year" in str(e.value)
    with pytest.raises(JournalFileError):
        reader(tally, date(2025, 12, 1), date(2026, 5, 31)).check_single_year()
    reader(tally, date(2025, 6, 1), date(2025, 6, 30)).check_single_year()


def test_mid_year_period_uses_balances_at_both_ends(tally):
    ds = reader(tally, date(2025, 6, 1), date(2025, 6, 30)).read()
    assert {j.number for j in ds.journals} == {"PI-1", "MEA-1"}
    assert check_completeness(ds).status == "complete"


def test_unknown_company_is_an_error(fake_tally):
    fake_tally.audit_books = books(company="Someone Else Ltd")
    from ca_ai.tally import TallyError
    with pytest.raises(TallyError):
        reader(fake_tally).read()


def test_guard_refuses_anything_but_export():
    sent = []

    class Spy:
        def send(self, xml):
            sent.append(xml)
            return "<ENVELOPE/>"
    g = ReadOnlyTally(Spy())
    g.send("<ENVELOPE><HEADER><TALLYREQUEST>Export</TALLYREQUEST></HEADER></ENVELOPE>")
    g.send("<ENVELOPE><HEADER><TALLYREQUEST>Export Data</TALLYREQUEST></HEADER></ENVELOPE>")
    for xml in ("<ENVELOPE><HEADER><TALLYREQUEST>Import Data</TALLYREQUEST></HEADER></ENVELOPE>",
                "<ENVELOPE><HEADER><TALLYREQUEST>Export</TALLYREQUEST></HEADER><IMPORTDATA/></ENVELOPE>",
                '<ENVELOPE><HEADER><TALLYREQUEST>Export</TALLYREQUEST></HEADER><X ACTION="Create"/></ENVELOPE>',
                "<ENVELOPE><HEADER><TALLYREQUEST>Export</TALLYREQUEST></HEADER><TALLYMESSAGE/></ENVELOPE>",
                "<ENVELOPE/>", "", "<TALLYREQUEST>Export</TALLYREQUEST><TALLYREQUEST>Import Data</TALLYREQUEST>"):
        with pytest.raises(ReadOnlyViolation):
            g.send(xml)
    assert len(sent) == 2


def test_guard_has_no_write_methods():
    public = {n for n in dir(ReadOnlyTally) if not n.startswith("_")}
    assert public == {"send", "is_running", "loaded_companies"}


# ---- through the service
def service(make_service, server, live=True):
    svc = make_service(tally=TallyClient(server.url))
    if live:
        svc.settings.audit_live = ("tally",)
    company = svc.create_company(COMPANY, COMPANY, f"{COMPANY} (Shadow)")
    return svc, company["id"]


def test_run_from_tally_through_the_service(make_service, tally):
    svc, cid = service(make_service, tally)
    v = svc.journal_testing.start_from_books(cid, "tally", "2025-04-01", "2026-03-31", "uk", "ca:CA Tester")
    assert v["status"] == "loading"
    svc.journal_testing.load(v["id"])
    v = svc.journal_testing.run_tests(v["id"], "ca:CA Tester")
    assert v["status"] == "tested" and v["counts"]["journals"] == 6 and v["completeness"]["status"] == "complete"
    assert v["source"] == "tally" and COMPANY in v["source_label"]
    assert v["capabilities"]["users"] in ("yes", "partial")


def test_run_from_tally_needs_the_company_open_and_sends_nothing_otherwise(make_service, fake_tally):
    fake_tally.audit_books = books()
    fake_tally.loaded_companies = ["Another Company"]
    svc, cid = service(make_service, fake_tally)
    fake_tally.requests.clear()
    with pytest.raises(WorkflowError) as e:
        svc.journal_testing.start_from_books(cid, "tally", "2025-04-01", "2026-03-31", "uk", "ca:T")
    assert e.value.status == 409 and "isn't loaded" in e.value.message
    assert not any("Day Book" in b for b in fake_tally.requests)


def test_tally_not_switched_on_by_default(make_service, tally):
    svc, cid = service(make_service, tally, live=False)
    with pytest.raises(WorkflowError) as e:
        svc.journal_testing.start_from_books(cid, "tally", "2025-04-01", "2026-03-31", "uk", "ca:T")
    assert e.value.status == 409 and not tally.requests


def test_source_must_match_the_clients_software(make_service, tally):
    svc, _ = service(make_service, tally)
    qb = svc.create_company("Other Ltd", "Other Ltd", software="quickbooks", quickbooks_realm="123")
    svc.settings.audit_live = ("tally", "quickbooks")
    with pytest.raises(WorkflowError) as e:
        svc.journal_testing.start_from_books(qb["id"], "tally", "2025-04-01", "2026-03-31", "uk", "ca:T")
    assert e.value.status == 409 and "QuickBooks" in e.value.message


def test_period_across_year_end_is_409_from_the_service(make_service, tally):
    svc, cid = service(make_service, tally)
    with pytest.raises(WorkflowError) as e:
        svc.journal_testing.start_from_books(cid, "tally", "2025-12-01", "2026-05-31", "uk", "ca:T")
    assert e.value.status == 409 and "financial year" in e.value.message


# ---- the Trial Balance report: only a ledger-wise answer is used
def test_real_group_wise_trial_balance_is_refused_not_mistied(fake_tally):
    from ca_ai.tally import TallyError
    real = (Path(__file__).parent / "fixtures" / "tally_trialbalance_groupwise_SYNTHETIC.xml").read_text(encoding="utf-8")
    fake_tally.audit_books = books(tb_answer=real)  # captured from the test company CA AI LAB: groups, no opening columns
    with pytest.raises(TallyError, match="upload a trial balance file"):
        reader(fake_tally).read()


def test_ledger_wise_trial_balance_skips_group_rows_and_ties(tally):
    ds = reader(tally).read()
    assert {r.account for r in ds.trial_balance} == {n for n, _, _ in BOOKS["ledgers"]}
    assert check_completeness(ds).status == "complete"


@pytest.mark.parametrize("answer", [
    "<ENVELOPE/>",
    # a ledger row that carries both a Dr and a Cr figure
    "<ENVELOPE><DSPACCNAME><DSPDISPNAME>Bank</DSPDISPNAME></DSPACCNAME><DSPACCINFO><DSPOPDRAMT><DSPOPDRAMTA>-5.00</DSPOPDRAMTA></DSPOPDRAMT>"
    "<DSPCLDRAMT><DSPCLDRAMTA>-5.00</DSPCLDRAMTA></DSPCLDRAMT><DSPCLCRAMT><DSPCLCRAMTA>3.00</DSPCLCRAMTA></DSPCLCRAMT></DSPACCINFO></ENVELOPE>",
    # opening columns present but the closing balances don't add up to zero
    "<ENVELOPE><DSPACCNAME><DSPDISPNAME>Bank</DSPDISPNAME></DSPACCNAME><DSPACCINFO><DSPOPDRAMT><DSPOPDRAMTA>-5.00</DSPOPDRAMTA></DSPOPDRAMT>"
    "<DSPCLDRAMT><DSPCLDRAMTA>-5.00</DSPCLDRAMTA></DSPCLDRAMT></DSPACCINFO></ENVELOPE>",
])
def test_odd_trial_balance_answers_are_refused(fake_tally, answer):
    from ca_ai.tally import TallyError
    fake_tally.audit_books = books(tb_answer=answer)
    with pytest.raises(TallyError):
        reader(fake_tally).read()


def test_second_real_group_wise_answer_with_opening_columns_is_refused_too(fake_tally):
    from ca_ai.tally import TallyError
    real = (Path(__file__).parent / "fixtures" / "tally_trialbalance_groupwise_with_opening_SYNTHETIC.xml").read_text(encoding="utf-8")
    fake_tally.audit_books = books(tb_answer=real)  # opening columns are there, but the rows are groups, not ledgers
    with pytest.raises(TallyError, match="upload a trial balance file"):
        reader(fake_tally).read()
