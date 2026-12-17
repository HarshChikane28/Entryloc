"""Step 1 of the 2026-11-16 plan: creating ledgers in the product (proposed → approved by the CA → created in the
shadow company, then the live company, before the vouchers that use them)."""
from fastapi.testclient import TestClient

from ca_ai.api import create_app
from ca_ai.mapping import NEW_LEDGER
from ca_ai.new_ledgers import NewLedgerError, check_group, clean_details, name_in_text, to_tally_xml
from ca_ai.tally import TallyClient

from conftest import LEDGERS, FakeLLM, signed_in

# Dates on the 1st, 2nd and 31st, as TallyPrime's educational mode requires.
NEW_PARTY_CSV = """Date,Narration,Chq./Ref.No.,Withdrawal Amt.,Deposit Amt.,Closing Balance
01/10/2026,OPENING BALANCE,,,,"2,00,000.00"
01/10/2026,UPI-STATE POWER-ELEC BILL,,"4,320.00",,"1,95,680.00"
02/10/2026,NEFT-RAJESH TRADERS-INV 77,,"5,000.00",,"1,90,680.00"
31/10/2026,IMPS-MYSTERY CREDIT 9921,,,"3,000.00","1,93,680.00"
"""


def model(messages, schema, tools):
    """A stand-in for Ministral: knows the electricity bill, proposes Rajesh Traders as a new ledger, and invents a
    party for the last line (which the code must refuse)."""
    line = messages[-1]["content"].split("Line to map:")[-1].upper()
    if "ELEC" in line:
        return {"ledger": "Electricity Charges", "reason": "electricity bill"}
    if "RAJESH" in line:
        return {"ledger": NEW_LEDGER, "new_name": "Rajesh Traders", "new_group": "Sundry Creditors",
                "reason": "payment to a supplier not in the list"}
    return {"ledger": NEW_LEDGER, "new_name": "Invented Exports Pvt Ltd", "new_group": "Sundry Debtors",
            "reason": "made up"}


def start(make_service, fake_tally):
    client = signed_in(TestClient(create_app(make_service(FakeLLM(model), TallyClient(fake_tally.url)))))
    cid = client.post("/companies", json={"name": "Example Traders Pvt Ltd"}).json()["id"]
    client.put(f"/companies/{cid}/ledgers", json={"ledgers": [{"name": l.name, "group": l.group} for l in LEDGERS]})
    r = client.post(f"/companies/{cid}/batches", files={"file": ("oct.csv", NEW_PARTY_CSV.encode(), "text/csv")},
                    data={"bank_ledger": "HDFC Bank"})
    assert r.status_code == 201, r.text
    return client, cid, r.json()["id"]


def test_rules_for_new_ledgers():
    assert check_group("sundry creditors") == "Sundry Creditors"
    assert check_group("Branch Expenses", ["Branch Expenses"]) == "Branch Expenses"  # a group the client already uses
    try:
        check_group("Finance Costs")
        raise AssertionError("a group Tally doesn't have must be refused")
    except NewLedgerError as e:
        assert "Indirect Expenses" in str(e)
    assert name_in_text("Rajesh Traders", "NEFT-RAJESH TRADERS-INV 77")
    assert not name_in_text("Rajesh Trading Co", "NEFT-RAJESH TRADERS-INV 77")
    assert not name_in_text("Raj", "NEFT-RAJESH TRADERS")  # whole words only
    details = clean_details({"gstin": "27aapfu0939f1zv", "address": "12 MG Road\n Pune ", "state": " Maharashtra "})
    assert details == {"gstin": "27AAPFU0939F1ZV", "address": ["12 MG Road", "Pune"], "state": "Maharashtra"}
    for bad in ({"gstin": "27AAPFU0939F1ZX"}, {"favourite_colour": "blue"}):
        try:
            clean_details(bad)
            raise AssertionError(f"{bad} must be refused")
        except NewLedgerError:
            pass
    xml = to_tally_xml("Rajesh Traders", "Sundry Creditors", details, "20230401")
    for part in ('<LEDGER NAME="Rajesh Traders" ACTION="Create">', "<PARENT>Sundry Creditors</PARENT>",
                 "<ISBILLWISEON>Yes</ISBILLWISEON>", "<GSTIN>27AAPFU0939F1ZV</GSTIN>", "<ADDRESS>Pune</ADDRESS>",
                 "<APPLICABLEFROM>20230401</APPLICABLEFROM>", "<STATE>Maharashtra</STATE>"):
        assert part in xml, part


def test_model_proposal_to_live_books(make_service, fake_tally):
    client, cid, bid = start(make_service, fake_tally)
    batch = client.get(f"/batches/{bid}").json()
    lines = {ln["line_no"]: ln for ln in batch["lines"]}
    # Line 2: the model proposed Rajesh Traders; it waits for the CA and blocks posting.
    assert lines[2]["ledger"] == "Rajesh Traders" and lines[2]["new_ledger"]["status"] == "proposed"
    assert batch["summary"]["new_ledgers_pending"] == 1
    assert [nl["name"] for nl in batch["new_ledgers"]] == ["Rajesh Traders"]
    # Line 3: the model invented a party the line doesn't name; code refused it, so the CA decides.
    assert lines[3]["ledger"] is None and "doesn't name" in lines[3]["reason"]
    assert [nl["name"] for nl in client.get(f"/companies/{cid}/new-ledgers").json()] == ["Rajesh Traders"]
    r = client.post(f"/batches/{bid}/post-shadow")
    assert r.status_code == 409 and any("waiting for the CA's approval" in p for p in r.json()["problems"])

    # The CA approves Rajesh Traders, adding its GSTIN, and books line 3 to a new ledger of their own.
    new_id = lines[2]["new_ledger"]["id"]
    approved = client.post(f"/new-ledgers/{new_id}/approve",
                           json={"reviewer": "CA Mehta", "details": {"gstin": "27AAPFU0939F1ZV"}}).json()
    assert approved["status"] == "approved" and approved["details"]["gstin"] == "27AAPFU0939F1ZV"
    r = client.post(f"/batches/{bid}/lines/3/new-ledger",
                    json={"name": "Mystery Customer", "group": "Sundry Debtors", "reviewer": "CA Mehta"})
    assert r.status_code == 201, r.text
    assert r.json()["line"]["ledger"] == "Mystery Customer" and r.json()["new_ledger"]["status"] == "approved"
    for n in (1, 2):
        client.patch(f"/batches/{bid}/lines/{n}", json={"ledger": lines[n]["ledger"], "reviewer": "CA Mehta"})

    # Shadow post: the two ledgers are created in the shadow company first, then the vouchers.
    batch = client.post(f"/batches/{bid}/post-shadow").json()
    assert batch["status"] == "shadow_posted" and batch["shadow_result"]["verified"], batch["shadow_result"]
    assert sorted(r["name"] for r in batch["shadow_result"]["ledgers"]) == ["Mystery Customer", "Rajesh Traders"]
    requests = fake_tally.requests
    creates = [i for i, x in enumerate(requests) if "<REPORTNAME>All Masters</REPORTNAME>" in x]
    vouchers = [i for i, x in enumerate(requests) if "<REPORTNAME>Vouchers</REPORTNAME>" in x]
    assert len(creates) == 2 and max(creates) < min(vouchers)
    assert all("(Shadow)</SVCURRENTCOMPANY>" in requests[i] for i in creates)
    assert "<GSTIN>27AAPFU0939F1ZV</GSTIN>" in requests[creates[0]] + requests[creates[1]]

    # Live post: created in the live company, then they join the client's ledger list.
    client.post(f"/batches/{bid}/approve", json={"reviewer": "CA Mehta"})
    sent_before = len(fake_tally.requests)
    batch = client.post(f"/batches/{bid}/post-live", json={"reviewer": "CA Mehta", "confirm": True}).json()
    assert batch["status"] == "posted", batch["live_result"]
    live_creates = [x for x in fake_tally.requests[sent_before:] if "<REPORTNAME>All Masters</REPORTNAME>" in x]
    assert len(live_creates) == 2 and all("<SVCURRENTCOMPANY>Example Traders Pvt Ltd</SVCURRENTCOMPANY>" in x
                                          for x in live_creates)
    assert {nl["status"] for nl in client.get(f"/companies/{cid}/new-ledgers").json()} == {"created"}
    names = {led["name"]: led["group"] for led in client.get(f"/companies/{cid}/ledgers").json()}
    assert names["Rajesh Traders"] == "Sundry Creditors" and names["Mystery Customer"] == "Sundry Debtors"
    actions = [e["action"] for e in client.get("/audit", params={"limit": 1000}).json()]
    for action in ("new_ledger_proposed", "new_ledger_approved", "ledger_created"):
        assert action in actions
    assert client.get("/audit/verify").json()["ok"]


def test_ledger_already_in_tally_under_another_group_is_never_overwritten(make_service, fake_tally):
    client, cid, bid = start(make_service, fake_tally)
    # The fake Tally holds "Shah & Sons" under Sundry Creditors; the CA's new ledger says Sundry Debtors.
    client.post(f"/batches/{bid}/lines/3/new-ledger",
                json={"name": "Shah & Sons", "group": "Sundry Debtors", "reviewer": "CA Mehta"})
    new_id = client.get(f"/companies/{cid}/new-ledgers", params={"status": "proposed"}).json()[0]["id"]
    client.post(f"/new-ledgers/{new_id}/approve", json={"reviewer": "CA Mehta"})
    for n, ledger in ((1, "Electricity Charges"), (2, "Rajesh Traders")):
        client.patch(f"/batches/{bid}/lines/{n}", json={"ledger": ledger, "reviewer": "CA Mehta"})
    before = len(fake_tally.requests)
    batch = client.post(f"/batches/{bid}/post-shadow").json()
    assert batch["status"] == "proposed" and not batch["shadow_result"]["verified"]
    assert any("already exists" in e and "Sundry Creditors" in e for e in batch["shadow_result"]["line_errors"])
    sent = fake_tally.requests[before:]
    assert not any("<REPORTNAME>Vouchers</REPORTNAME>" in x for x in sent)  # no voucher went to Tally
    assert not any('<LEDGER NAME="Shah &amp; Sons"' in x for x in sent)  # and the ledger was not touched


def test_validation_rejection_and_a_refused_ledger(make_service, fake_tally):
    client, cid, bid = start(make_service, fake_tally)
    bad = [({"name": "HDFC Bank", "group": "Bank Accounts"}, "already in the ledger list"),
           ({"name": "rajesh traders", "group": "Sundry Creditors"}, "already a new ledger"),
           ({"name": "New Co", "group": "Finance Costs"}, "Tally has no group"),
           ({"name": "New Co", "group": "Sundry Debtors", "details": {"gstin": "27AAPFU0939F1ZX"}}, "GSTIN")]
    for body, why in bad:
        r = client.post(f"/companies/{cid}/new-ledgers", json={**body, "proposed_by": "Asha (article)"})
        assert r.status_code == 400 and why in r.json()["detail"], (body, r.json())

    # Rejecting the model's proposal clears the line, which needs a CA decision again.
    new_id = client.get(f"/companies/{cid}/new-ledgers").json()[0]["id"]
    assert client.post(f"/new-ledgers/{new_id}/reject", json={"reviewer": "CA Mehta"}).json()["status"] == "rejected"
    line2 = next(ln for ln in client.get(f"/batches/{bid}").json()["lines"] if ln["line_no"] == 2)
    assert line2["ledger"] is None and line2["new_ledger"] is None
    assert client.post(f"/new-ledgers/{new_id}/approve", json={"reviewer": "CA Mehta"}).status_code == 409

    # Tally refuses a ledger at the live post: no voucher is sent and the batch stays approved, to retry.
    client.post(f"/batches/{bid}/lines/2/new-ledger",
                json={"name": "Refused Ledger", "group": "Sundry Creditors", "reviewer": "CA Mehta"})
    client.post(f"/batches/{bid}/lines/3/new-ledger",
                json={"name": "Mystery Customer", "group": "Sundry Debtors", "reviewer": "CA Mehta"})
    client.patch(f"/batches/{bid}/lines/1", json={"ledger": "Electricity Charges", "reviewer": "CA Mehta"})
    batch = client.post(f"/batches/{bid}/post-shadow").json()
    assert batch["status"] == "proposed" and "Could not set 'GSTIN'" in " ".join(batch["shadow_result"]["line_errors"])
