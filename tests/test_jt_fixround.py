"""Fix round for audit mode: Tally request shapes, stale results, upload refusals, column mapping. All synthetic."""
from __future__ import annotations

import re
from datetime import date

import pytest

from ca_ai.journals import rules
from ca_ai.journals.sources import ledger_file
from ca_ai.journals.sources.guards import ReadOnlyTally, ReadOnlyViolation
from ca_ai.journals.sources.tally_reader import trial_balance_request
from ca_ai.service import WorkflowError
from test_jt_adversarial import ACTOR, BANK, PE, PS, RENT, gl, pair, start, tb_csv
from test_jt_tally_reader import BOOKS, COMPANY, END, START, books, reader


def test_tally_reader_never_sends_a_period_ledger_collection_or_closing_balances(fake_tally):
    fake_tally.audit_books = books()
    reader(fake_tally).read()
    ledger = [b for b in fake_tally.requests if "<ID>CaAiJtLedgers</ID>" in b]
    assert len(ledger) == 1
    assert "SVFROMDATE" not in ledger[0] and "SVTODATE" not in ledger[0] and "BALANCE" not in ledger[0]
    assert all("CLOSINGBALANCE" not in b for b in fake_tally.requests)
    assert sum("<REPORTNAME>Trial Balance</REPORTNAME>" in b for b in fake_tally.requests) == 1


def test_trial_balance_request_is_a_plain_export():
    xml = trial_balance_request("Northgate Trading Ltd", date(2025, 4, 1), date(2026, 3, 31))
    ReadOnlyTally._check(xml)
    assert "<REPORTNAME>Trial Balance</REPORTNAME>" in xml and "<SVFROMDATE>20250401</SVFROMDATE>" in xml


def test_a_company_named_import_data_is_not_a_write():
    ReadOnlyTally._check("<ENVELOPE><HEADER><TALLYREQUEST>Export</TALLYREQUEST></HEADER><BODY><X>Import Data Ltd ACTION=1</X>"
                         "</BODY></ENVELOPE>")
    with pytest.raises(ReadOnlyViolation):
        ReadOnlyTally._check("<ENVELOPE><HEADER><TALLYREQUEST>Export</TALLYREQUEST></HEADER><X Action = 'x'/></ENVELOPE>")


def test_changing_parameters_after_the_tests_makes_the_results_stale(svc_, ):
    svc, jt = svc_
    rid = jt.start_sample("main", ACTOR)["id"]
    v = jt.view(rid)
    assert v["status"] == "tested" and not v["results_stale"] and v["tested_params"]["period_end_days"] == 5
    v = jt.set_params(rid, {"period_end_days": 0}, ACTOR)
    assert v["status"] == "loaded" and v["results_stale"] and v["tested_params"]["period_end_days"] == 5
    assert v["params"]["period_end_days"] == 0
    assert any(e["action"] == "jt_results_stale" for e in svc.audit.entries(50))
    v = jt.run_tests(rid, ACTOR)
    assert v["status"] == "tested" and not v["results_stale"] and v["tested_params"]["period_end_days"] == 0


def test_view_exposes_the_currency_the_books_use(svc_):
    _, jt = svc_
    assert jt.view(jt.start_sample("main", ACTOR)["id"])["currency"] == "GBP"


def test_rules_version_and_manual_journal_names():
    assert rules.RULES_VERSION == "jt-2"
    for name in ("Adjusting Journal", "manual journal entry", "Reversing Journal", "JOURNAL ENTRY"):
        assert ledger_file.norm_header(name) in ledger_file.MANUAL_VALUES


def test_a_trial_balance_uploaded_as_the_ledger_is_refused_at_upload(svc_):
    _, jt = svc_
    with pytest.raises(WorkflowError) as e:
        jt.start_from_files(None, "Northgate Trading Ltd", PS, PE, "uk", ("gl.csv", tb_csv("1000,Bank,cash,0,-90.00")), None,
                            None, None, False, ACTOR)
    assert e.value.status == 400 and "trial balance" in e.value.message


def test_a_bank_statement_is_refused_at_upload(svc_):
    _, jt = svc_
    stmt = b"Date,Narration,Chq./Ref.No.,Withdrawal Amt.,Deposit Amt.,Closing Balance\n01/10/2026,OPENING BALANCE,,,,\"2,000.00\"\n"
    with pytest.raises(WorkflowError) as e:
        jt.start_from_files(None, "Northgate Trading Ltd", PS, PE, "uk", ("stmt.csv", stmt), None, None, None, False, ACTOR)
    assert e.value.status == 400 and "bank statement" in e.value.message


def test_preview_offers_the_headings_when_columns_cannot_be_found(svc_):
    _, jt = svc_
    data = b"Alpha,Beta,Gamma,Delta\n1,2,3,4\n5,6,7,8\n"
    p = jt.preview_file(data, "odd.csv", None, "uk", None)
    assert p["needs_mapping"] and p["header"] == ["Alpha", "Beta", "Gamma", "Delta"] and "journal_id" in p["required_roles"]


@pytest.mark.parametrize("heading", ["Trans #", "Num", "Doc No", "Document No", "Entry", "Voucher", "Ref No", "Txn No", "Transaction No"])
def test_journal_id_heading_synonyms(heading):
    csv = (f"{heading},Date,Account,Debit,Credit\nJ1,2025-06-10,Rent,5.00,\nJ1,2025-06-10,Bank,,5.00\n").encode()
    p = ledger_file.preview_gl(csv, "x.csv", "ymd")
    assert p["columns"]["journal_id"] == heading


def test_same_files_for_the_same_label_are_still_duplicates(svc_):
    svc, jt = svc_
    g = gl(pair("J1", "2025-06-10", RENT, BANK, "100.00"))
    t = tb_csv("1000,Bank Current Account,cash,0,-100.00", "6100,Rent,expense,0,100.00")
    start(svc, g, t, dup=True)
    with pytest.raises(WorkflowError) as e:
        jt.start_from_files(None, "Northgate Trading Ltd", PS, PE, "uk", ("gl.csv", g), ("tb.csv", t), None, "ymd", False, ACTOR)
    assert e.value.status == 409


@pytest.fixture
def svc_(make_service):
    svc = make_service()
    return svc, svc.journal_testing
