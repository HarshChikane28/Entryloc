"""The whole workflow through the HTTP API, as the frontend will use it."""
from fastapi.testclient import TestClient

from ca_ai.api import create_app
from ca_ai.tally import TallyClient

from conftest import LEDGERS, STATEMENT_CSV, FakeLLM, keyword_mapper, signed_in

KEYWORDS = {"ELEC": "Electricity Charges", "SALARY": "Salaries", "ATM": "Cash"}


def setup_company(client):
    cid = client.post("/companies", json={"name": "Example Traders Pvt Ltd"}).json()["id"]
    r = client.put(f"/companies/{cid}/ledgers", json={"ledgers": [{"name": l.name, "group": l.group} for l in LEDGERS]})
    assert r.status_code == 200 and r.json()["count"] == len(LEDGERS)
    return cid


def upload(client, cid, text=STATEMENT_CSV):
    r = client.post(f"/companies/{cid}/batches", files={"file": ("statement.csv", text.encode(), "text/csv")},
                    data={"bank_ledger": "HDFC Bank"})
    assert r.status_code == 201, r.text
    return r.json()["id"]


def test_full_flow_from_statement_to_live_books(make_service, fake_tally):
    llm = FakeLLM(keyword_mapper(KEYWORDS))
    client = signed_in(TestClient(create_app(make_service(llm, TallyClient(fake_tally.url)))))
    cid = setup_company(client)
    company = client.get(f"/companies/{cid}").json()
    assert company["shadow_company"] == "Example Traders Pvt Ltd (Shadow)"

    bid = upload(client, cid)
    batch = client.get(f"/batches/{bid}").json()
    assert batch["status"] == "proposed" and batch["summary"]["lines"] == 4
    lines = {ln["line_no"]: ln for ln in batch["lines"]}
    assert lines[1]["ledger"] == "Electricity Charges" and lines[1]["voucher_type"] == "Payment"
    assert lines[3]["ledger"] == "Cash" and lines[3]["voucher_type"] == "Contra"
    assert lines[4]["ledger"] is None  # the model asked the CA about Shah Metals

    # Can't post with a line that has no ledger.
    r = client.post(f"/batches/{bid}/post-shadow")
    assert r.status_code == 409 and any("line 4" in p for p in r.json()["problems"])

    # The CA decides line 4 and confirms the model's choices on 1-3.
    r = client.patch(f"/batches/{bid}/lines/4", json={"ledger": "Shah Metals (Sundry Creditors)", "reviewer": "CA Mehta"})
    assert r.status_code == 200 and r.json()["rule"]["status"] == "active"
    for n in (1, 2, 3):
        r = client.patch(f"/batches/{bid}/lines/{n}", json={"ledger": lines[n]["ledger"], "reviewer": "CA Mehta"})
        assert r.status_code == 200

    # Approval needs the shadow company first.
    assert client.post(f"/batches/{bid}/approve", json={"reviewer": "CA Mehta"}).status_code == 409

    batch = client.post(f"/batches/{bid}/post-shadow").json()
    assert batch["status"] == "shadow_posted" and batch["shadow_result"]["verified"]
    assert "(Shadow)</SVCURRENTCOMPANY>" in fake_tally.requests[-1]

    assert client.post(f"/batches/{bid}/post-live", json={"reviewer": "CA Mehta", "confirm": True}).status_code == 409
    assert client.post(f"/batches/{bid}/approve", json={"reviewer": "CA Mehta"}).json()["status"] == "approved"
    assert client.patch(f"/batches/{bid}/lines/1", json={"ledger": "Office Expenses", "reviewer": "x"}).status_code == 409
    assert client.post(f"/batches/{bid}/post-live", json={"reviewer": "CA Mehta"}).status_code == 400  # no confirm

    batch = client.post(f"/batches/{bid}/post-live", json={"reviewer": "CA Mehta", "confirm": True}).json()
    assert batch["status"] == "posted" and batch["live_result"]["created"] == 4
    assert "<SVCURRENTCOMPANY>Example Traders Pvt Ltd</SVCURRENTCOMPANY>" in fake_tally.requests[-1]
    assert client.post(f"/batches/{bid}/post-live", json={"reviewer": "CA Mehta", "confirm": True}).status_code == 409

    # The CA's decision was learned: next month's Shah Metals payment is mapped by rule, without the model.
    calls_before = len(llm.calls)
    next_month = STATEMENT_CSV.replace("INV 2231", "INV 2290")
    batch2 = client.get(f"/batches/{upload(client, cid, next_month)}").json()
    shah = next(ln for ln in batch2["lines"] if "SHAH" in ln["narration"])
    assert shah["source"] == "rule" and shah["ledger"] == "Shah Metals (Sundry Creditors)" and not shah["needs_review"]
    assert len(llm.calls) - calls_before == 0  # lines 1-3 are rules now too
    assert client.get(f"/companies/{cid}/rules").json()

    verify = client.get("/audit/verify").json()
    assert verify == {"ok": True, "problems": []}
    actions = [e["action"] for e in client.get("/audit", params={"limit": 1000}).json()]
    for action in ("statement_imported", "line_mapped", "line_reviewed", "posted_to_shadow", "batch_approved", "posted_to_live"):
        assert action in actions


def test_tally_errors_in_the_shadow_company_block_approval(make_service, fake_tally):
    client = signed_in(TestClient(create_app(make_service(FakeLLM(keyword_mapper({})), TallyClient(fake_tally.url)))))
    cid = setup_company(client)
    ledgers = [{"name": l.name, "group": l.group} for l in LEDGERS] + [{"name": "Missing Ledger", "group": "Indirect Expenses"}]
    client.put(f"/companies/{cid}/ledgers", json={"ledgers": ledgers})
    bid = upload(client, cid)
    for n in (1, 2, 3, 4):
        client.patch(f"/batches/{bid}/lines/{n}", json={"ledger": "Missing Ledger", "reviewer": "CA"})
    batch = client.post(f"/batches/{bid}/post-shadow").json()
    assert batch["status"] == "proposed" and not batch["shadow_result"]["verified"]
    assert batch["shadow_result"]["line_errors"] == ["Ledger 'Missing Ledger' does not exist!"]
    assert client.post(f"/batches/{bid}/approve", json={"reviewer": "CA"}).status_code == 409


def test_ledger_upload_statement_errors_and_xml_preview(make_service):
    client = signed_in(TestClient(create_app(make_service(FakeLLM(keyword_mapper(KEYWORDS))))))
    cid = client.post("/companies", json={"name": "Example Traders Pvt Ltd"}).json()["id"]
    r = client.post(f"/companies/{cid}/batches", files={"file": ("s.csv", STATEMENT_CSV.encode(), "text/csv")},
                    data={"bank_ledger": "HDFC Bank"})
    assert r.status_code == 400 and "ledger list first" in r.json()["detail"]

    csv_text = "ledger,group\n" + "\n".join(f"{l.name},{l.group}" for l in LEDGERS)
    assert client.post(f"/companies/{cid}/ledgers/upload",
                       files={"file": ("ledgers.csv", csv_text.encode(), "text/csv")}).json()["count"] == len(LEDGERS)
    r = client.post(f"/companies/{cid}/batches", files={"file": ("s.pdf", b"%PDF", "application/pdf")},
                    data={"bank_ledger": "HDFC Bank"})
    assert r.status_code == 400 and "PDF" in r.json()["detail"]

    bid = upload(client, cid)
    assert client.get(f"/batches/{bid}/tally.xml").status_code == 409  # line 4 has no ledger yet
    client.patch(f"/batches/{bid}/lines/4", json={"ledger": "Shah Metals (Sundry Creditors)", "reviewer": "CA"})
    xml = client.get(f"/batches/{bid}/tally.xml", params={"target": "live"})
    assert xml.status_code == 200 and "<VOUCHER " in xml.text
    assert client.get("/batches/999").status_code == 404


def test_ask_uses_tools(make_service):
    from ca_ai.llm import ChatReply

    replies = [ChatReply("", tool_calls=[{"function": {"name": "calculate", "arguments": {"expression": "245000*1/100"}}}]),
               ChatReply("TDS is Rs 2,450.00.")]
    client = signed_in(TestClient(create_app(make_service(FakeLLM(lambda *_: replies.pop(0))))))
    cid = setup_company(client)
    r = client.post(f"/companies/{cid}/ask", json={"question": "TDS at 1% on Rs 2,45,000?"}).json()
    assert r["answer"] == "TDS is Rs 2,450.00." and r["steps"][0]["result"]["result"] == "2450.00"


def test_health(make_service, fake_tally):
    client = signed_in(TestClient(create_app(make_service(None, TallyClient(fake_tally.url)))))
    health = client.get("/health").json()
    assert health["status"] == "ok" and health["tally_running"] is True and health["audit_log"] == "ok"


def test_cors_allows_only_local_frontends(make_service):
    client = signed_in(TestClient(create_app(make_service())))
    ok = client.get("/health", headers={"Origin": "http://localhost:5173"})
    assert ok.headers.get("access-control-allow-origin") == "http://localhost:5173"
    other = client.get("/health", headers={"Origin": "https://evil.example"})
    assert "access-control-allow-origin" not in other.headers
