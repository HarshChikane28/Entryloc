"""QuickBooks clients in the app: accounts as ledgers, "check with QuickBooks" instead of a copy company, then
approval and posting as journal entries, each read back, never twice. Uses the fake Intuit from test_quickbooks."""
import json

import pytest

from ca_ai import quickbooks as qb
from ca_ai.service import WorkflowError
from test_quickbooks import FakeIntuit

STATEMENT = """Statement of account,,,,,
Date,Narration,Chq./Ref.No.,Withdrawal Amt.,Deposit Amt.,Closing Balance
01/10/2026,OPENING BALANCE,,,,"5,000.00"
02/10/2026,DD-NORTHGATE PROPERTIES-RENT OCT,,"1,200.00",,"3,800.00"
05/10/2026,FPS-RIVERSIDE BAKERY LTD-INV 41,,,"650.00","4,450.00"
"""


@pytest.fixture
def qb_setup(make_service, tmp_path):
    fake = FakeIntuit()
    fake.accounts.append({"Id": "79", "Name": "Sales", "FullyQualifiedName": "Sales", "AccountType": "Income",
                          "Active": True})
    fake.accounts.append({"Id": "90", "Name": "Old Account", "FullyQualifiedName": "Old Account",
                          "AccountType": "Expense", "Active": False})
    oauth = qb.OAuth(qb.AppKeys("client-abc", "secret-xyz"), qb.TokenStore(tmp_path / "tokens.json"), fake)
    oauth.finish("code-1", "9130")
    svc = make_service()
    svc.quickbooks = lambda realm: qb.QuickBooksClient(oauth, realm)
    company = svc.create_company("Riverside Bakery Ltd", software="quickbooks", quickbooks_realm="9130")
    return svc, fake, company["id"]


def statement(svc, cid, rent="Rent", sale="Sales"):
    svc.sync_ledgers(cid)
    b = svc.create_batch(cid, "s.csv", STATEMENT.encode(), "Checking")["id"]
    svc.map_batch(b)
    lines = svc.batch_view(b)["lines"]
    svc.review_line(b, lines[0]["line_no"], rent, "Jane Smith")
    svc.review_line(b, lines[1]["line_no"], sale, "Jane Smith")
    return b


def posted_entries(fake):
    return [e for e in fake.entries.values()]


def test_accounts_become_the_ledger_list_with_matching_groups(qb_setup):
    svc, fake, cid = qb_setup
    assert svc.sync_ledgers(cid)["count"] == 4  # the inactive account is left out
    by_name = {led["name"]: led for led in svc.ledgers(cid)}
    assert by_name["Checking"]["group"] == "Bank Accounts" and by_name["Checking"]["is_cash_or_bank"]
    assert by_name["Rent"]["group"] == "Indirect Expenses"
    assert by_name["Sales"]["group"] == "Sales Accounts"
    assert by_name["Accounts Receivable (A/R)"]["group"] == "Sundry Debtors"
    assert "Old Account" not in by_name


def test_check_sends_nothing_then_approve_and_post_each_line_once(qb_setup):
    svc, fake, cid = qb_setup
    b = statement(svc, cid)
    view = svc.post_shadow(b, actor="ca:Jane Smith")
    assert view["status"] == "shadow_posted"
    assert view["shadow_result"]["software"] == "quickbooks" and view["shadow_result"]["verified"]
    assert not any(m == "POST" and "journalentry" in u for m, u, *_ in fake.calls)  # the check posts nothing

    with pytest.raises(WorkflowError):
        svc.post_live(b, "Jane Smith", confirm=True)  # not approved yet
    svc.approve(b, "Jane Smith")
    view = svc.post_live(b, "Jane Smith", confirm=True)
    assert view["status"] == "posted", view["live_result"]
    entries = posted_entries(fake)
    assert sorted(e["DocNumber"] for e in entries) == [f"{svc.qb_number_prefix()}{b}-1", f"{svc.qb_number_prefix()}{b}-2"]
    rent = next(e for e in entries if e["DocNumber"] == f"{svc.qb_number_prefix()}{b}-1")
    lines = {(ln["JournalEntryLineDetail"]["PostingType"], ln["JournalEntryLineDetail"]["AccountRef"]["value"],
              ln["Amount"]) for ln in rent["Line"]}
    assert lines == {("Debit", "7", 1200.0), ("Credit", "35", 1200.0)}  # rent debited, bank credited
    sale = next(e for e in entries if e["DocNumber"] == f"{svc.qb_number_prefix()}{b}-2")
    assert {ln["JournalEntryLineDetail"]["PostingType"] + ln["JournalEntryLineDetail"]["AccountRef"]["value"]
            for ln in sale["Line"]} == {"Debit35", "Credit79"}
    assert all(p["read_back_ok"] for p in view["live_result"]["posted"].values())
    with pytest.raises(WorkflowError):
        svc.post_live(b, "Jane Smith", confirm=True)  # posted: never again
    assert len(posted_entries(fake)) == 2
    actions = [e["action"] for e in svc.audit.entries()]
    assert "checked_with_quickbooks" in actions and "posted_to_quickbooks" in actions


def test_check_reports_every_problem_and_blocks_approval(qb_setup):
    svc, fake, cid = qb_setup
    b = statement(svc, cid, sale="Accounts Receivable (A/R)")  # A/R needs a customer on the line
    view = svc.post_shadow(b, actor="ca:Jane Smith")
    assert view["status"] == "proposed" and not view["shadow_result"]["ok"]
    assert any("line 2" in p and "customer" in p for p in view["shadow_result"]["line_errors"])
    with pytest.raises(WorkflowError) as e:
        svc.approve(b, "Jane Smith")
    assert "check the statement with QuickBooks" in e.value.message
    assert posted_entries(fake) == []


def test_a_failed_line_is_retried_without_reposting_the_others(qb_setup):
    svc, fake, cid = qb_setup
    b = statement(svc, cid)
    svc.post_shadow(b, actor="ca:Jane Smith")
    svc.approve(b, "Jane Smith")
    fake.accounts[-2]["Active"] = False  # someone made Sales inactive in QuickBooks after the check
    view = svc.post_live(b, "Jane Smith", confirm=True)
    assert view["status"] == "post_failed"
    assert [e["DocNumber"] for e in posted_entries(fake)] == [f"{svc.qb_number_prefix()}{b}-1"]
    assert any("line 2" in p and "inactive" in p for p in view["live_result"]["line_errors"])
    fake.accounts[-2]["Active"] = True
    view = svc.post_live(b, "Jane Smith", confirm=True)
    assert view["status"] == "posted"
    assert sorted(e["DocNumber"] for e in posted_entries(fake)) == [f"{svc.qb_number_prefix()}{b}-1", f"{svc.qb_number_prefix()}{b}-2"]  # line 1 not sent again


def test_a_number_already_in_quickbooks_is_never_posted_again(qb_setup):
    svc, fake, cid = qb_setup
    b = statement(svc, cid)
    svc.post_shadow(b, actor="ca:Jane Smith")
    svc.approve(b, "Jane Smith")
    fake.entries["999"] = {"Id": "999", "DocNumber": f"{svc.qb_number_prefix()}{b}-1", "Line": []}  # e.g. posted before a crash
    view = svc.post_live(b, "Jane Smith", confirm=True)
    assert view["status"] == "post_failed"
    assert any("line 1" in p and "already used" in p for p in view["live_result"]["line_errors"])
    assert sorted(e["DocNumber"] for e in posted_entries(fake)) == [f"{svc.qb_number_prefix()}{b}-1", f"{svc.qb_number_prefix()}{b}-2"]  # only the fake's own


def test_numbers_are_unique_per_install_and_fit_quickbooks(qb_setup, make_service):
    svc, fake, cid = qb_setup
    p = svc.qb_number_prefix()
    assert p == svc.qb_number_prefix() and p.startswith("EL") and len(p) == 7  # kept, not made again
    assert len(f"{p}99999-9999") <= qb.DOC_NUMBER_MAX


def test_no_tallyprime_date_warning_on_quickbooks_clients(qb_setup):
    svc, fake, cid = qb_setup
    b = statement(svc, cid)  # dates on the 2nd and 5th: TallyPrime educational mode would warn about the 5th
    assert not [c for c in svc.checks(b) if c["code"] == "educational_date"]


def test_tally_actions_still_refused_for_quickbooks_clients(qb_setup):
    svc, fake, cid = qb_setup
    with pytest.raises(WorkflowError) as e:
        svc.sync_ledgers_from_tally(cid)
    assert "TallyPrime clients" in e.value.message


def test_api_reads_accounts_checks_and_posts(qb_setup, tmp_path):
    from fastapi.testclient import TestClient

    from ca_ai.api import create_app
    from conftest import signed_in
    svc, fake, cid = qb_setup
    client = signed_in(TestClient(create_app(svc)))
    assert client.post(f"/companies/{cid}/ledgers/sync").json()["count"] == 4
    b = client.post(f"/companies/{cid}/batches", files={"file": ("s.csv", STATEMENT.encode(), "text/csv")},
                    data={"bank_ledger": "Checking"}).json()["id"]
    svc.map_batch(b)
    for n, led in ((1, "Rent"), (2, "Sales")):
        assert client.patch(f"/batches/{b}/lines/{n}", json={"ledger": led}).status_code == 200
    assert client.post(f"/batches/{b}/post-shadow").json()["status"] == "shadow_posted"
    assert client.post(f"/batches/{b}/approve", json={}).json()["status"] == "approved"
    r = client.post(f"/batches/{b}/post-live", json={"confirm": True}).json()
    assert r["status"] == "posted" and r["live_result"]["company"] == "Sandbox Company_UK_1"
    assert json.dumps(r).count("access-") == 0  # no token ever in an answer


# ---- connecting a QuickBooks company from the app

def _free_port():
    import socket
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def test_connect_from_the_app_catches_intuits_answer_on_this_pc(make_service, tmp_path):
    import threading
    import time
    import urllib.parse
    import urllib.request
    port, fake = _free_port(), FakeIntuit()
    keys = qb.AppKeys("client-abc", "secret-xyz", redirect_uri=f"http://localhost:{port}/quickbooks/callback")
    store = qb.TokenStore(tmp_path / "tokens.json")
    svc = make_service()
    svc.quickbooks_oauth = lambda: qb.OAuth(keys, store, fake)
    opened = []

    def browser(url):  # stands in for the person signing in on Intuit's page and clicking Connect
        opened.append(url)
        state = urllib.parse.parse_qs(urllib.parse.urlparse(url).query)["state"][0]
        back = f"http://127.0.0.1:{port}/quickbooks/callback?code=c-1&state={state}&realmId=4620"
        threading.Thread(target=lambda: urllib.request.urlopen(back, timeout=10).read(), daemon=True).start()
    svc.open_browser = browser
    assert svc.start_quickbooks_connect("ca:Jane Smith")["status"] == "waiting"
    for _ in range(100):
        if svc.quickbooks_connect_status()["status"] != "waiting":
            break
        time.sleep(0.05)
    status = svc.quickbooks_connect_status()
    assert status == {"status": "connected", "mode": "local", "realm_id": "4620", "company": "Sandbox Company_UK_1"}
    assert opened and opened[0].startswith(qb.AUTH_URL)
    assert store.get("4620")["refresh_token"] == "refresh-1"
    assert "access-" not in json.dumps(status)  # no token in the answer
    assert [e for e in svc.audit.entries() if e["action"] == "quickbooks_connected"][-1]["details"]["realm_id"] == "4620"


def test_connect_by_pasting_the_address_and_disconnect(make_service, tmp_path):
    import urllib.parse
    fake = FakeIntuit()
    keys = qb.AppKeys("client-abc", "secret-xyz", redirect_uri=qb.INTUIT_PLAYGROUND_REDIRECT)
    store = qb.TokenStore(tmp_path / "tokens.json")
    svc = make_service()
    svc.quickbooks_oauth = lambda: qb.OAuth(keys, store, fake)
    opened = []
    svc.open_browser = opened.append
    assert svc.start_quickbooks_connect("ca:Jane Smith")["mode"] == "paste"
    with pytest.raises(WorkflowError):
        svc.start_quickbooks_connect("ca:Jane Smith")  # one sign-in at a time
    state = urllib.parse.parse_qs(urllib.parse.urlparse(opened[0]).query)["state"][0]
    with pytest.raises(WorkflowError):
        svc.finish_quickbooks_connect(f"{qb.INTUIT_PLAYGROUND_REDIRECT}?code=c&state=wrong&realmId=77", "ca:Jane Smith")
    done = svc.finish_quickbooks_connect(f"{qb.INTUIT_PLAYGROUND_REDIRECT}?code=c&state={state}&realmId=77", "ca:Jane Smith")
    assert done["status"] == "connected" and done["realm_id"] == "77"
    svc.create_company("Riverside Bakery Ltd", software="quickbooks", quickbooks_realm="77")
    with pytest.raises(WorkflowError) as e:
        svc.disconnect_quickbooks("77", "ca:Jane Smith")  # a client keeps its books there
    assert "Riverside Bakery Ltd" in e.value.message and store.get("77")


def test_disconnect_revokes_an_unused_company(make_service, tmp_path):
    fake = FakeIntuit()
    store = qb.TokenStore(tmp_path / "tokens.json")
    oauth = qb.OAuth(qb.AppKeys("client-abc", "secret-xyz"), store, fake)
    oauth.finish("code-1", "9130")
    svc = make_service()
    svc.quickbooks_oauth = lambda: oauth
    svc.disconnect_quickbooks("9130", "ca:Jane Smith")
    assert store.get("9130") is None and any(u.startswith(qb.REVOKE_URL) for _, u, *_ in fake.calls)


def test_connect_without_app_keys_says_what_to_do(make_service):
    svc = make_service()  # conftest: no QuickBooks keys in tests
    with pytest.raises(WorkflowError) as e:
        svc.start_quickbooks_connect("ca:Jane Smith")
    assert e.value.status == 409 and svc.quickbooks_connect_status()["status"] == "idle"
