"""QuickBooks Online connector (2026-11-18). A fake Intuit answers in memory; nothing goes to the internet."""
import json
import time
import urllib.parse
from datetime import date
from decimal import Decimal

import pytest

from ca_ai import quickbooks as qb
from ca_ai.vouchers import Entry, Voucher


class FakeIntuit:
    """Answers the token endpoint and a tiny QuickBooks company. Records every call."""

    def __init__(self):
        self.calls = []
        self.accounts = [
            {"Id": "35", "Name": "Checking", "FullyQualifiedName": "Checking", "AccountType": "Bank", "Active": True},
            {"Id": "7", "Name": "Rent", "FullyQualifiedName": "Rent", "AccountType": "Expense", "Active": True},
            {"Id": "84", "Name": "Accounts Receivable (A/R)", "FullyQualifiedName": "Accounts Receivable (A/R)",
             "AccountType": "Accounts Receivable", "Active": True},
        ]
        self.entries = {}
        self.issued = 0
        self.expire_next_api_call = False

    def _token(self):
        self.issued += 1
        return 200, json.dumps({"access_token": f"access-{self.issued}", "refresh_token": f"refresh-{self.issued}",
                                "expires_in": 3600, "x_refresh_token_expires_in": 8640000}).encode()

    def __call__(self, method, url, headers, body):
        qb.require_intuit(url)  # the same host check the real transport does
        self.calls.append((method, url, headers, body))
        parsed = urllib.parse.urlparse(url)
        if url.startswith(qb.TOKEN_URL):
            return self._token()
        if url.startswith(qb.REVOKE_URL):
            return 200, b"{}"
        if self.expire_next_api_call:
            self.expire_next_api_call = False
            return 401, b'{"fault": {"error": [{"message": "AuthenticationFailed"}]}}'
        path = parsed.path.split("/v3/company/")[1].split("/", 1)[1]
        q = urllib.parse.parse_qs(parsed.query)
        if path == "query":
            sql = q["query"][0]
            if "from Account" in sql:
                return 200, json.dumps({"QueryResponse": {"Account": self.accounts}}).encode()
            if "from JournalEntry" in sql:
                num = sql.split("DocNumber = '")[1].split("'")[0]
                rows = [e for e in self.entries.values() if e.get("DocNumber") == num]
                return 200, json.dumps({"QueryResponse": {"JournalEntry": rows} if rows else {}}).encode()
        if path == "account" and method == "POST":
            a = json.loads(body)
            new = {"Id": str(100 + len(self.accounts)), "FullyQualifiedName": a["Name"], "Active": True, **a}
            self.accounts.append(new)
            return 200, json.dumps({"Account": new}).encode()
        if path == "journalentry" and method == "POST":
            je = {"Id": str(500 + len(self.entries)), **json.loads(body)}
            self.entries[je["Id"]] = je
            return 200, json.dumps({"JournalEntry": je}).encode()
        if path.startswith("journalentry/"):
            return 200, json.dumps({"JournalEntry": self.entries[path.split("/")[1]]}).encode()
        if path.startswith("companyinfo/"):
            return 200, b'{"CompanyInfo": {"CompanyName": "Sandbox Company_UK_1"}}'
        return 404, b'{"Fault": {"Error": [{"Message": "not found"}]}}'


@pytest.fixture
def setup(tmp_path):
    fake = FakeIntuit()
    keys = qb.AppKeys("client-abc", "secret-xyz")
    store = qb.TokenStore(tmp_path / "tokens.json")
    oauth = qb.OAuth(keys, store, fake)
    oauth.finish("code-1", "9130")
    return fake, oauth, store, qb.QuickBooksClient(oauth, "9130")


def test_only_intuit_https_hosts_and_no_production_yet():
    qb.require_intuit("https://sandbox-quickbooks.api.intuit.com/v3/company/1/query")
    for bad in ("http://sandbox-quickbooks.api.intuit.com/x", "https://example.com/x",
                "https://quickbooks.api.intuit.com.evil.com/x"):
        with pytest.raises(qb.EgressBlocked):
            qb.require_intuit(bad)
    with pytest.raises(qb.QuickBooksError, match="production"):
        qb.AppKeys("a", "b", environment="production").check()
    with pytest.raises(qb.QuickBooksError, match="on this PC"):
        qb.AppKeys("a", "b", redirect_uri="https://example.com/cb").check()
    assert "secret" not in repr(qb.AppKeys("a", "secret-value"))


def test_sign_in_url_and_token_storage(setup):
    fake, oauth, store, _ = setup
    url = urllib.parse.urlparse(oauth.authorize_url("state-1"))
    q = urllib.parse.parse_qs(url.query)
    assert url.netloc == "appcenter.intuit.com"
    assert q["scope"] == [qb.SCOPE] and q["state"] == ["state-1"] and q["response_type"] == ["code"]
    assert q["redirect_uri"] == [qb.DEFAULT_REDIRECT]
    method, _, headers, body = fake.calls[0]
    assert headers["Authorization"].startswith("Basic ") and b"grant_type=authorization_code" in body
    status = store.status()
    assert status[0]["realm_id"] == "9130" and status[0]["refresh_valid_for_days"] >= 99
    assert "access-1" not in json.dumps(status)  # status never shows token values


def test_expired_access_refreshes_and_keeps_the_newest_refresh_token(setup):
    fake, oauth, store, client = setup
    fake.expire_next_api_call = True
    assert client.company_name() == "Sandbox Company_UK_1"
    tok = store.get("9130")
    assert tok["refresh_token"] == "refresh-2"  # rotated value saved
    refresh_calls = [c for c in fake.calls if c[1].startswith(qb.TOKEN_URL) and b"refresh_token" in c[3]]
    assert len(refresh_calls) == 1 and b"refresh-1" in refresh_calls[0][3]


def test_access_token_refreshes_before_it_runs_out(setup):
    fake, oauth, store, _ = setup
    data = json.loads(store.path.read_text())
    data["9130"]["access_expires_at"] = time.time() + 30
    store.path.write_text(json.dumps(data))
    assert oauth.access_token("9130") == "access-2"


def test_accounts_and_create_account_never_changes_an_existing_one(setup):
    fake, _, _, client = setup
    assert {a["name"] for a in client.accounts()} == {"Checking", "Rent", "Accounts Receivable (A/R)"}
    assert client.create_account("rent", "Expense")["already_there"] is True
    with pytest.raises(qb.QuickBooksError, match="already exists as Expense"):
        client.create_account("Rent", "Income")
    made = client.create_account("Air Conditioner", "Fixed Asset")
    assert made["already_there"] is False and made["type"] == "Fixed Asset"
    with pytest.raises(qb.QuickBooksError, match="isn't a QuickBooks account type"):
        client.create_account("X", "Fixed Assets")
    posts = [c for c in fake.calls if c[0] == "POST" and "/account?" in c[1]]
    assert len(posts) == 1


def test_journal_entry_payload_and_post_with_read_back(setup):
    fake, _, _, client = setup
    v = Voucher("Journal", date(2026, 11, 1), "Office rent, November",
                [Entry("Rent", Decimal("1250.50")), Entry("Checking", Decimal("-1250.50"))], number="EL/3/7")
    accounts = {a["full_name"]: a for a in client.accounts()}
    payload = qb.journal_entry_payload(v, accounts)
    assert payload["TxnDate"] == "2026-11-01" and payload["DocNumber"] == "EL/3/7"
    assert [(l["JournalEntryLineDetail"]["PostingType"], l["JournalEntryLineDetail"]["AccountRef"]["value"],
             l["Amount"]) for l in payload["Line"]] == [("Debit", "7", 1250.5), ("Credit", "35", 1250.5)]
    result = client.post_journal_entry(payload, request_id="req-1")
    assert result["read_back_ok"] is True and result["doc_number"] == "EL/3/7"
    post = next(c for c in fake.calls if c[0] == "POST" and "/journalentry?" in c[1])
    assert "requestid=req-1" in post[1] and "minorversion=75" in post[1]
    with pytest.raises(qb.QuickBooksError, match="already used"):
        client.post_journal_entry(payload)


def test_entry_problems_are_all_reported_before_sending(setup):
    _, _, _, client = setup
    accounts = {a["full_name"]: a for a in client.accounts()}
    v = Voucher("Journal", date(2026, 11, 1), "bad",
                [Entry("Rent", Decimal("10")), Entry("Missing Ledger", Decimal("-5")),
                 Entry("Accounts Receivable (A/R)", Decimal("-4"))], number="X" * 22)
    with pytest.raises(qb.QuickBooksError) as err:
        qb.journal_entry_payload(v, accounts)
    text = " ".join(err.value.problems)
    assert "don't balance" in text and "longer than QuickBooks allows" in text
    assert "no account 'Missing Ledger'" in text and "needs a customer" in text
    ok = Voucher("Journal", date(2026, 11, 1), "customer paid",
                 [Entry("Checking", Decimal("4")), Entry("Accounts Receivable (A/R)", Decimal("-4"))])
    payload = qb.journal_entry_payload(ok, accounts, {"Accounts Receivable (A/R)": {"type": "Customer", "id": "58"}})
    assert payload["Line"][1]["JournalEntryLineDetail"]["Entity"] == {"Type": "Customer", "EntityRef": {"value": "58"}}


def test_disconnect_revokes_and_forgets(setup):
    fake, oauth, store, _ = setup
    oauth.disconnect("9130")
    assert store.get("9130") is None
    assert any(c[1] == qb.REVOKE_URL for c in fake.calls)


def test_missing_keys_file_says_how_to_make_it(tmp_path):
    with pytest.raises(qb.QuickBooksError) as err:
        qb.AppKeys.load(tmp_path / "none.json")
    assert any("client_secret" in p for p in err.value.problems)


def test_browser_sign_in_round_trip_on_this_pc(tmp_path):
    """The local callback catches Intuit's redirect, checks the state, and saves tokens for the realmId."""
    import socket
    import threading
    import urllib.request

    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    fake = FakeIntuit()
    keys = qb.AppKeys("client-abc", "secret-xyz", redirect_uri=f"http://localhost:{port}/quickbooks/callback")
    oauth = qb.OAuth(keys, qb.TokenStore(tmp_path / "t.json"), fake)

    def browser(url):  # stands in for the user signing in on Intuit's page
        state = urllib.parse.parse_qs(urllib.parse.urlparse(url).query)["state"][0]
        back = f"http://127.0.0.1:{port}/quickbooks/callback?code=c-9&state={state}&realmId=4620"
        threading.Thread(target=lambda: urllib.request.urlopen(back, timeout=10).read(), daemon=True).start()

    assert qb.connect_in_browser(oauth, timeout_s=10, open_browser=browser) == "4620"
    assert oauth.store.get("4620")["refresh_token"] == "refresh-1"


def test_keys_from_environment_variables(monkeypatch, tmp_path):
    monkeypatch.setenv("ENTRYLOC_QB_CLIENT_ID", "id-from-env")
    monkeypatch.setenv("ENTRYLOC_QB_CLIENT_SECRET", "secret-from-env")
    monkeypatch.setenv("ENTRYLOC_QB_REDIRECT_URI", qb.INTUIT_PLAYGROUND_REDIRECT)
    keys = qb.AppKeys.load(tmp_path / "no-file.json")
    assert keys.client_id == "id-from-env" and keys.environment == "sandbox" and not keys.catches_locally
    assert "secret-from-env" not in repr(keys)


def test_paste_sign_in_with_intuits_quick_start_redirect(tmp_path):
    fake = FakeIntuit()
    keys = qb.AppKeys("client-abc", "secret-xyz", redirect_uri=qb.INTUIT_PLAYGROUND_REDIRECT)
    oauth = qb.OAuth(keys, qb.TokenStore(tmp_path / "t.json"), fake)
    seen = {}

    def browser(url):
        seen["state"] = urllib.parse.parse_qs(urllib.parse.urlparse(url).query)["state"][0]

    def paste(prompt):
        return f"{qb.INTUIT_PLAYGROUND_REDIRECT}?code=c-1&state={seen['state']}&realmId=777"

    assert qb.connect_by_paste(oauth, paste, browser) == "777"
    token_call = next(c for c in fake.calls if c[1] == qb.TOKEN_URL)
    assert urllib.parse.quote(qb.INTUIT_PLAYGROUND_REDIRECT, safe="").encode() in token_call[3]
    with pytest.raises(qb.QuickBooksError, match="different sign-in"):
        qb.connect_by_paste(oauth, lambda p: f"{qb.INTUIT_PLAYGROUND_REDIRECT}?code=c&state=old&realmId=1", browser)
    with pytest.raises(qb.QuickBooksError, match="isn't the app's redirect"):
        qb.connect_by_paste(oauth, lambda p: "https://example.com/?code=c", browser)


# ---------- VAT (UK and other non-US companies), added 2026-12-14 ----------

UK_ACCOUNTS = {
    "Current": {"id": "1", "full_name": "Current", "type": "Bank", "active": True},
    "Stationery": {"id": "2", "full_name": "Stationery", "type": "Expense", "active": True},
    "Sales": {"id": "3", "full_name": "Sales", "type": "Income", "active": True},
}
P = Decimal
UK_CODES = {  # shaped like QuickBooksClient.vat_codes() on Intuit's UK sandbox company
    "20.0% S": {"id": "3", "sales": [{"id": "4", "name": "SS-20.0", "percent": P("20")}],
                "purchase": [{"id": "3", "name": "SP-20.0", "percent": P("20")}]},
    "0.0% Z": {"id": "10", "sales": [{"id": "17", "name": "ZS", "percent": P("0")}],
               "purchase": [{"id": "16", "name": "ZP", "percent": P("0")}]},
    "20.0% ECG": {"id": "7", "sales": [], "purchase": [{"id": "6", "name": "ECSP-20.0", "percent": P("20")},
                                                       {"id": "12", "name": "ECPGS-20.0", "percent": P("-20")}]},
}


def test_vat_purchase_net_line_plus_vat_balances_against_gross_bank():
    v = Voucher("Journal", date(2026, 12, 14), "Paper", [Entry("Stationery", P("100.00")),
                                                         Entry("Current", P("-120.00"))], number="EL-1")
    p = qb.journal_entry_payload(v, UK_ACCOUNTS, vat={"Stationery": "20.0% S"}, vat_codes=UK_CODES)
    d = p["Line"][0]["JournalEntryLineDetail"]
    assert d["TaxCodeRef"] == {"value": "3"} and d["TaxApplicableOn"] == "Purchase" and d["TaxAmount"] == 20.0
    assert "TaxCodeRef" not in p["Line"][1]["JournalEntryLineDetail"]
    tl = p["TxnTaxDetail"]["TaxLine"][0]
    assert tl["Amount"] == 20.0 and tl["TaxLineDetail"]["TaxRateRef"] == {"value": "3"}
    assert tl["TaxLineDetail"]["NetAmountTaxable"] == 100.0 and p["TxnTaxDetail"]["TotalTax"] == 20.0
    assert qb.same_lines(p, p) and qb.total_vat(p) == "20.00"


def test_vat_sale_uses_the_sales_rate_and_rounds_to_the_penny():
    v = Voucher("Journal", date(2026, 12, 14), "Sale", [Entry("Current", P("40.20")), Entry("Sales", P("-33.50"))])
    p = qb.journal_entry_payload(v, UK_ACCOUNTS, vat={"Sales": "20.0% S"}, vat_codes=UK_CODES)
    d = p["Line"][1]["JournalEntryLineDetail"]
    assert d["TaxApplicableOn"] == "Sales" and d["TaxAmount"] == 6.70
    assert p["TxnTaxDetail"]["TaxLine"][0]["TaxLineDetail"]["TaxRateRef"] == {"value": "4"}
    assert p["TxnTaxDetail"]["TaxLine"][0]["Amount"] == -6.70 and p["TxnTaxDetail"]["TotalTax"] == -6.70


def test_vat_problems_are_reported_together():
    v = Voucher("Journal", date(2026, 12, 14), "x", [Entry("Stationery", P("100")), Entry("Current", P("-100"))])
    with pytest.raises(qb.QuickBooksError) as e:  # VAT counted: 100 + 20 against 100
        qb.journal_entry_payload(v, UK_ACCOUNTS, vat={"Stationery": "20.0% S"}, vat_codes=UK_CODES)
    assert e.value.problems == ["debits and credits don't balance once VAT of 20.00 is counted"]
    with pytest.raises(qb.QuickBooksError) as e:
        qb.journal_entry_payload(v, UK_ACCOUNTS, vat={"Stationery": "20.0% ECG", "Rent": "20.0% S"},
                                 vat_codes=UK_CODES)
    assert any("isn't on this entry" in x for x in e.value.problems)
    assert any("2 purchase rates" in x for x in e.value.problems)
    assert not any("balance" in x for x in e.value.problems)
    with pytest.raises(qb.QuickBooksError) as e:  # a US company has no VAT codes
        qb.journal_entry_payload(v, UK_ACCOUNTS, vat={"Stationery": "20.0% S"}, vat_codes={})
    assert e.value.problems == ["no VAT code '20.0% S' in QuickBooks (this company has no VAT codes)"]


def test_no_vat_keeps_the_old_payload_exactly():
    v = Voucher("Journal", date(2026, 12, 14), "x", [Entry("Stationery", P("5")), Entry("Current", P("-5"))])
    p = qb.journal_entry_payload(v, UK_ACCOUNTS)
    assert "TxnTaxDetail" not in p and "GlobalTaxCalculation" not in p
    assert all("TaxCodeRef" not in ln["JournalEntryLineDetail"] for ln in p["Line"])
