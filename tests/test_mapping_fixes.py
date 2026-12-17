"""The three mapping fixes from the 2026-11-17 bank-statement run on Tally's demo data:
1. learn within the statement: one CA decision maps the other lines with the same pattern by rule, straight away;
2. a new party's group follows the money: in → Sundry Debtors, out → Sundry Creditors;
3. payment words and bank names are cleaned out of a proposed ledger name."""
from fastapi.testclient import TestClient

from ca_ai.api import create_app
from ca_ai.mapping import NEW_LEDGER, clean_party_name
from ca_ai.tally import TallyClient

from conftest import LEDGERS, FakeLLM, signed_in

# Dates on the 1st, 2nd and 31st, as TallyPrime's educational mode requires.
CSV = """Date,Narration,Chq./Ref.No.,Withdrawal Amt.,Deposit Amt.,Closing Balance
01/10/2026,OPENING BALANCE,,,,"2,00,000.00"
01/10/2026,CHQ PAID-SUPERFOODS-INV 101,,"1,000.00",,"1,99,000.00"
01/10/2026,CHQ PAID-SUPERFOODS-INV 102,,"2,000.00",,"1,97,000.00"
02/10/2026,CHQ PAID-SUPERFOODS-INV 103,,"3,000.00",,"1,94,000.00"
02/10/2026,CHEQUE-ALFA PROVISIONS-HDFC BANK,,,"5,000.00","1,99,000.00"
31/10/2026,NEFT-BMS MART-KOTAK MAHINDRA BANK,,"6,000.00",,"1,93,000.00"
"""


def model(messages, schema, tools):
    """Ministral's mistakes from the run, scripted: asks about every SuperFoods line, calls a customer a supplier and
    copies the payment word and bank name into the proposed name."""
    line = messages[-1]["content"].split("Line to map:")[-1].upper()
    if "ALFA" in line:
        return {"ledger": NEW_LEDGER, "new_name": "Cheque - Alfa Provisions - HDFC Bank",
                "new_group": "Sundry Creditors", "reason": "party not in the list"}
    if "BMS" in line:
        return {"ledger": NEW_LEDGER, "new_name": "BMS Mart - Kotak Mahindra Bank (India)",
                "new_group": "Sundry Debtors", "reason": "party not in the list"}
    return {"ledger": "ASK CA", "reason": "not clear"}


def start(make_service, fake_tally):
    svc = make_service(FakeLLM(model), TallyClient(fake_tally.url))
    client = signed_in(TestClient(create_app(svc)))
    cid = client.post("/companies", json={"name": "Example Traders Pvt Ltd"}).json()["id"]
    client.put(f"/companies/{cid}/ledgers", json={"ledgers": [{"name": l.name, "group": l.group} for l in LEDGERS]})
    r = client.post(f"/companies/{cid}/batches", files={"file": ("oct.csv", CSV.encode(), "text/csv")},
                    data={"bank_ledger": "HDFC Bank"})
    assert r.status_code == 201, r.text
    return svc, client, cid, r.json()["id"]


def test_clean_party_name():
    assert clean_party_name("Cheque - Rent") == "Rent"
    assert clean_party_name("Candles and Matches - HDFC Bank") == "Candles and Matches"
    assert clean_party_name("Inter Bank Transfer - AVN Traders - Kotak Mahindra Bank (India)") == "AVN Traders"
    assert clean_party_name("Cheque - Alfa Provisions - 000001") == "Alfa Provisions"
    assert clean_party_name("Rajesh Traders") == "Rajesh Traders"
    assert clean_party_name("Cheque") == "Cheque"  # nothing left → kept, the CA decides
    assert clean_party_name("Shah-Mehta Traders") == "Shah-Mehta Traders"  # a hyphen inside a name stays


def test_group_follows_the_money_and_names_are_cleaned(make_service, fake_tally):
    svc, client, cid, bid = start(make_service, fake_tally)
    new = {nl["name"]: nl["group"] for nl in client.get(f"/companies/{cid}/new-ledgers").json()}
    assert new == {"Alfa Provisions": "Sundry Debtors",  # money in: a customer, though the model said supplier
                   "BMS Mart": "Sundry Creditors"}       # money out: a supplier, though the model said customer
    lines = {ln["line_no"]: ln for ln in client.get(f"/batches/{bid}").json()["lines"]}
    assert lines[4]["ledger"] == "Alfa Provisions" and lines[5]["ledger"] == "BMS Mart"


def test_one_ca_decision_maps_the_same_lines(make_service, fake_tally):
    svc, client, cid, bid = start(make_service, fake_tally)
    lines = {ln["line_no"]: ln for ln in client.get(f"/batches/{bid}").json()["lines"]}
    assert [lines[n]["ledger"] for n in (1, 2, 3)] == [None, None, None]  # the model asked about all three

    out = svc.review_line(bid, 1, "Shah Metals (Sundry Creditors)", "CA Mehta")
    assert out["rule"]["status"] == "active" and out["also_mapped"] == [2, 3]
    lines = {ln["line_no"]: ln for ln in client.get(f"/batches/{bid}").json()["lines"]}
    for n in (2, 3):
        assert lines[n]["ledger"] == "Shah Metals (Sundry Creditors)" and lines[n]["source"] == "rule"
        assert "line 1" in lines[n]["reason"]
    assert lines[4]["ledger"] == "Alfa Provisions"  # a different pattern is left alone

    # A line the CA already reviewed is never changed by a later rule.
    svc.review_line(bid, 2, "Office Expenses", "CA Mehta", "this one was office supplies")
    out = svc.review_line(bid, 1, "Shah Metals (Sundry Creditors)", "CA Mehta")
    assert 2 not in out["also_mapped"]
    lines = {ln["line_no"]: ln for ln in client.get(f"/batches/{bid}").json()["lines"]}
    assert lines[2]["ledger"] == "Office Expenses"
    actions = [e["action"] for e in client.get("/audit", params={"limit": 1000}).json()]
    assert "lines_mapped_by_rule" in actions and client.get("/audit/verify").json()["ok"]


# ---- 2026-11-17, second round (Harsh: "Yes, fix them"): name match and the model's second look
SECOND_CSV = """Date,Narration,Chq./Ref.No.,Withdrawal Amt.,Deposit Amt.,Closing Balance
01/10/2026,OPENING BALANCE,,,,"2,00,000.00"
01/10/2026,Cheque - Salaries,,"1,000.00",,"1,99,000.00"
02/10/2026,Cheque - Water Charges,,"2,000.00",,"1,97,000.00"
31/10/2026,Cheque/DD - BMS Mart - Kotak Mahindra Bank (India),,,"3,000.00","2,00,000.00"
"""


def second_look_model(messages, schema, tools):
    """The demo run's two mistakes: a similar-sounding ledger, and the bank named in the line. On the second look it
    proposes Water Charges but sticks with the cash ledger for BMS Mart."""
    line = messages[1]["content"].split("Line to map:")[-1].upper()
    second = len(messages) > 2
    if "WATER" in line:
        if second:
            return {"ledger": NEW_LEDGER, "new_name": "Water Charges", "new_group": "Indirect Expenses",
                    "reason": "not in the list"}
        return {"ledger": "Electricity Charges", "reason": "a utility bill"}
    if "BMS" in line:
        return {"ledger": "Cash", "reason": "a bank is named"}
    return {"ledger": "ASK CA", "reason": "not clear"}


def test_name_match_and_second_look(make_service, fake_tally):
    llm = FakeLLM(second_look_model)
    svc = make_service(llm, TallyClient(fake_tally.url))
    client = signed_in(TestClient(create_app(svc)))
    cid = client.post("/companies", json={"name": "Example Traders Pvt Ltd"}).json()["id"]
    client.put(f"/companies/{cid}/ledgers", json={"ledgers": [{"name": l.name, "group": l.group} for l in LEDGERS]})
    r = client.post(f"/companies/{cid}/batches", files={"file": ("oct.csv", SECOND_CSV.encode(), "text/csv")},
                    data={"bank_ledger": "HDFC Bank"})
    assert r.status_code == 201, r.text
    lines = {ln["line_no"]: ln for ln in client.get(f"/batches/{r.json()['id']}").json()["lines"]}
    # Line 1 names a ledger in the list: code picks it, the model is never asked.
    assert lines[1]["ledger"] == "Salaries" and lines[1]["source"] == "name"
    assert not any("SALARIES" in c["messages"][1]["content"].upper().split("LINE TO MAP:")[-1] for c in llm.calls)
    # Line 2: Electricity Charges for a water bill → second look → a Water Charges proposal.
    assert lines[2]["ledger"] == "Water Charges" and lines[2]["new_ledger"]["status"] == "proposed"
    water = [c for c in llm.calls if "WATER" in c["messages"][1]["content"].upper()]
    assert len(water) == 2 and "'Water Charges'" in water[1]["messages"][-1]["content"]
    # Line 3: the cash ledger, twice, for a line that names BMS Mart → the CA decides.
    assert lines[3]["ledger"] is None and "BMS Mart" in lines[3]["reason"]


def test_bank_names_versus_bank_words():
    from ca_ai.mapping import is_bank_name, named_in_line
    for bank in ("HDFC Bank", "Kotak Mahindra Bank (India)", "Bank of Baroda", "DBS (India)", "XYZ Bank Ltd"):
        assert is_bank_name(bank), bank
    for not_bank in ("Bank Charges", "Bank Interest", "Bankers Club"):
        assert not is_bank_name(not_bank), not_bank
    assert named_in_line("Cheque - Bank Charges") == "Bank Charges"
    assert named_in_line("Cheque/DD - BMS Mart - Kotak Mahindra Bank (India)") == "BMS Mart"
    assert named_in_line("NEFT-RAJESH TRADERS-INV 77") is None  # free text: nothing taken out


def test_ask_ca_on_a_named_line_gets_a_second_look(make_service, fake_tally):
    """Run 2 (2026-11-17): the model asked the CA about 72 lines that plainly name a party or expense."""
    csv = """Date,Narration,Chq./Ref.No.,Withdrawal Amt.,Deposit Amt.,Closing Balance
01/10/2026,OPENING BALANCE,,,,"2,00,000.00"
01/10/2026,Cheque - Rent,,"1,000.00",,"1,99,000.00"
02/10/2026,Cheque - HDFC Bank (India),,"2,000.00",,"1,97,000.00"
31/10/2026,UPI-9876543210-REF 55,,"3,000.00",,"1,94,000.00"
"""

    def asks_first(messages, schema, tools):
        if len(messages) > 2:
            return {"ledger": NEW_LEDGER, "new_name": "Rent", "new_group": "Indirect Expenses", "reason": "rent"}
        return {"ledger": "ASK CA", "reason": "Rent ledger not in list"}

    llm = FakeLLM(asks_first)
    svc = make_service(llm, TallyClient(fake_tally.url))
    client = signed_in(TestClient(create_app(svc)))
    cid = client.post("/companies", json={"name": "Example Traders Pvt Ltd"}).json()["id"]
    client.put(f"/companies/{cid}/ledgers", json={"ledgers": [{"name": l.name, "group": l.group} for l in LEDGERS]})
    bid = client.post(f"/companies/{cid}/batches", files={"file": ("oct.csv", csv.encode(), "text/csv")},
                      data={"bank_ledger": "HDFC Bank"}).json()["id"]
    lines = {ln["line_no"]: ln for ln in client.get(f"/batches/{bid}").json()["lines"]}
    assert lines[1]["ledger"] == "Rent" and lines[1]["new_ledger"]["status"] == "proposed"
    # Only a bank's name, or free text: no second look, the CA decides.
    assert lines[2]["ledger"] is None and lines[3]["ledger"] is None
    assert len(llm.calls) == 4  # two for Rent, one each for the other two
