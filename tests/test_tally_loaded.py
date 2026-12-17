"""Ledger-file checks (a bank statement is refused) and the open-company checks before anything goes to TallyPrime."""
import pytest
from fastapi.testclient import TestClient

from ca_ai.api import create_app
from ca_ai.ledgers import LedgerFileError, read_ledgers
from ca_ai.tally import TallyClient, TallyError

from conftest import LEDGERS, FakeLLM, keyword_mapper, signed_in
from test_api import KEYWORDS, setup_company, upload

# A copy of the synthetic HDFC statement used for manual testing.
BANK_STATEMENT = """"SYNTHETIC TEST DATA - made up for testing Entryloc, not a real bank statement",,,,,
HDFC Bank - Statement of account (synthetic),,,,,
Account No: XXXX0000 (synthetic)   Period: 01/10/2024 to 31/12/2024,,,,,
Date,Narration,Chq./Ref.No.,Withdrawal Amt.,Deposit Amt.,Closing Balance
01/10/2024,OPENING BALANCE,,,,500000.00
01/10/2024,NEFT CR-NATIONAL TRADERS-INV 1021,N240110021,,118000.00,618000.00
01/10/2024,ATM WDL-ANDHERI EAST,,20000.00,,598000.00
02/10/2024,NEFT DR-TITAN CORPORATION-BILL 7781,N240210088,85000.00,,513000.00
02/10/2024,UPI-MSEDCL-ELECTRICITY BILL OCT,429812345601,6480.00,,506520.00
31/10/2024,RTGS CR-UNITED TRADERS-INV 1033,R243110005,,236000.00,742520.00
31/10/2024,NEFT DR-SHREE PROPERTIES-OFFICE RENT OCT,N243110041,45000.00,,697520.00
31/10/2024,SALARY OCT-NEFT BATCH 12 EMPLOYEES,SAL1024,162000.00,,535520.00
31/10/2024,CHRG-SMS ALERT CHARGES QTR,,17.70,,535502.30
01/11/2024,IMPS-TRF TO ICICI BANK A/C XX4410 SELF,430111223344,100000.00,,435502.30
01/11/2024,UPI/430198765432/PAYMENT/9xxxxxx551@ybl,430198765432,2350.00,,433152.30
02/11/2024,NEFT CR-NATIONAL TRADERS-PART PAYMENT,N240211017,,50000.00,483152.30
02/11/2024,BILLDESK-AIRTEL POSTPAID-98XXXXXX21,BD9921876,1180.00,,481972.30
01/12/2024,CASH DEPOSIT-BRANCH 0123,,,30000.00,511972.30
01/12/2024,NEFT DR-TITAN CORPORATION-ADVANCE,N240112055,25000.00,,486972.30
02/12/2024,GST PAYMENT-CPIN 24120200012345,CPIN24120200012345,18540.00,,468432.30
31/12/2024,INT CREDIT-SB INTEREST Q3,,,3212.00,471644.30
31/12/2024,POS-CROMA-ANDHERI-AC SERVICE,POS77120,4720.00,,466924.30
31/12/2024,NEFT CR-UNITED TRADERS-INV 1047,N243112009,,59000.00,525924.30
"""

BAD_MESSAGE = "This looks like a bank statement, not a ledger list."


def test_read_ledgers_refuses_a_bank_statement():
    with pytest.raises(LedgerFileError, match="bank statement"):
        read_ledgers(BANK_STATEMENT.encode(), "statement.csv")


@pytest.mark.parametrize("text", [
    "Date,Narration,Withdrawal Amt.,Deposit Amt.\n01/10/2024,ATM,100.00,\n02/10/2024,NEFT,,200.00\n",
    "ledger,group\n01/10/2024,\n02/10/2024,\n31/10/2024,\n",
    "ledger,group\nCash,\nRent,\nSalaries,\nBank,Bank Accounts\n",
])
def test_read_ledgers_refuses_other_junk(text):
    with pytest.raises(LedgerFileError):
        read_ledgers(text.encode(), "x.csv")


def test_read_ledgers_still_accepts_real_lists():
    assert [l.name for l in read_ledgers(b"Electricity Charges\nRent\nNorthgate Trading Ltd\n", "l.csv")] == \
        ["Electricity Charges", "Rent", "Northgate Trading Ltd"]
    got = read_ledgers(b"ledger,group\nElectricity Charges,Indirect Expenses\nSuspense,Suspense A/c\n", "l.csv")
    assert got[1].group == "Suspense A/c"
    assert len(read_ledgers(b"Ledger Name,Under\nCash,Cash-in-Hand\nSales,Sales Accounts\n", "l.csv")) == 2
    assert len(read_ledgers(open(r"D:\ca-ai\testdata\ledgers_TEMPLATE.csv", "rb").read(), "t.csv")) >= 4 \
        if __import__("os").path.exists(r"D:\ca-ai\testdata\ledgers_TEMPLATE.csv") else True


def test_ledger_upload_api_refuses_a_statement_and_keeps_the_old_list(make_service):
    client = signed_in(TestClient(create_app(make_service(None))))
    cid = setup_company(client)
    r = client.post(f"/companies/{cid}/ledgers/upload", files={"file": ("s.csv", BANK_STATEMENT.encode(), "text/csv")})
    assert r.status_code == 400 and BAD_MESSAGE in r.json()["detail"]
    assert len(client.get(f"/companies/{cid}/ledgers").json()) == len(LEDGERS)


# ---- loaded companies
def test_tally_companies_endpoint(make_service, fake_tally):
    client = signed_in(TestClient(create_app(make_service(None, TallyClient(fake_tally.url)))))
    fake_tally.loaded_companies = ["Northgate Trading Ltd", "Aldwych Supplies Ltd"]
    assert client.get("/tally/companies").json() == [{"name": "Aldwych Supplies Ltd", "books_from": "20230401"},
                                                     {"name": "Northgate Trading Ltd", "books_from": "20230401"}]
    assert TallyClient(fake_tally.url).loaded_companies()["Northgate Trading Ltd"] == "20230401"


def test_tally_companies_endpoint_503_when_tally_is_down(make_service):
    client = signed_in(TestClient(create_app(make_service(None, TallyClient("http://127.0.0.1:1")))))
    r = client.get("/tally/companies")
    assert r.status_code == 503 and "TallyPrime" in r.json()["detail"]
    with pytest.raises(TallyError):
        TallyClient("http://127.0.0.1:1", timeout=2).loaded_companies()


def _imports(fake_tally):
    return [r for r in fake_tally.requests if "<TALLYREQUEST>Import Data</TALLYREQUEST>" in r]


def test_sync_for_an_unloaded_company_is_refused(make_service, fake_tally):
    client = signed_in(TestClient(create_app(make_service(None, TallyClient(fake_tally.url)))))
    cid = client.post("/companies", json={"name": "Northgate Trading Ltd"}).json()["id"]
    fake_tally.loaded_companies = ["Something Else Ltd"]
    before = len(fake_tally.requests)
    r = client.post(f"/companies/{cid}/ledgers/sync")
    assert r.status_code == 409
    assert r.json()["detail"] == ("Open Northgate Trading Ltd in TallyPrime first: it isn't loaded, "
                                  "so Entryloc didn't send anything.")
    assert not any("CaAiLedgers" in q for q in fake_tally.requests[before:])
    fake_tally.loaded_companies = ["  northgate   trading LTD "]  # case and spacing don't matter
    assert client.post(f"/companies/{cid}/ledgers/sync").status_code == 200


def test_posting_for_an_unloaded_company_sends_no_import(make_service, fake_tally):
    client = signed_in(TestClient(create_app(make_service(FakeLLM(keyword_mapper(KEYWORDS)), TallyClient(fake_tally.url)))))
    cid = setup_company(client)  # Example Traders Pvt Ltd, with its (Shadow) copy
    bid = upload(client, cid)
    lines = {ln["line_no"]: ln for ln in client.get(f"/batches/{bid}").json()["lines"]}
    client.patch(f"/batches/{bid}/lines/4", json={"ledger": "Shah Metals (Sundry Creditors)", "reviewer": "CA"})
    for n in (1, 2, 3):
        client.patch(f"/batches/{bid}/lines/{n}", json={"ledger": lines[n]["ledger"], "reviewer": "CA"})

    fake_tally.loaded_companies = ["Example Traders Pvt Ltd"]  # the copy isn't open
    r = client.post(f"/batches/{bid}/post-shadow")
    assert r.status_code == 409 and "Open Example Traders Pvt Ltd (Shadow) in TallyPrime first" in r.json()["detail"]
    assert _imports(fake_tally) == []

    fake_tally.loaded_companies = None  # both open again
    assert client.post(f"/batches/{bid}/post-shadow").json()["status"] == "shadow_posted"
    assert client.post(f"/batches/{bid}/approve", json={"reviewer": "CA"}).json()["status"] == "approved"

    fake_tally.loaded_companies = ["Example Traders Pvt Ltd (Shadow)"]  # the real books were closed meanwhile
    imports = len(_imports(fake_tally))
    r = client.post(f"/batches/{bid}/post-live", json={"reviewer": "CA", "confirm": True})
    assert r.status_code == 409 and "Open Example Traders Pvt Ltd in TallyPrime first" in r.json()["detail"]
    assert len(_imports(fake_tally)) == imports
    assert client.get(f"/batches/{bid}").json()["status"] == "approved"
