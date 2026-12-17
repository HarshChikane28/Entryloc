"""Voucher numbering (2026-11-16): a real TallyPrime company with Manual numbering and "Prevent duplicates" refused
vouchers sent without a number. The CA chooses the numbering per client; "next free number" is built first."""
from fastapi.testclient import TestClient

from ca_ai.api import create_app
from ca_ai.numbering import next_free, settings_differ
from ca_ai.tally import TallyClient

from conftest import LEDGERS, STATEMENT_CSV, FakeLLM, keyword_mapper, signed_in

LIVE, COPY = "Example Traders Pvt Ltd", "Example Traders Pvt Ltd (Shadow)"
KEYWORDS = {"ELEC": "Electricity Charges", "SALARY": "Salaries", "ATM": "Cash", "SHAH": "Shah Metals (Sundry Creditors)"}


def test_next_free_and_settings_rules():
    assert next_free(["101", "102", "STEP1-1", "CHQ-7", " 105 "], 3) == ["106", "107", "108"]
    assert next_free([], 2) == ["1", "2"]
    same = {"Payment": {"method": "Manual", "prevent_duplicates": True}}
    assert settings_differ(same, same, ["Payment"]) == []
    other = {"Payment": {"method": "Manual", "prevent_duplicates": False}}
    assert "prevent duplicates No" in settings_differ(other, same, ["Payment"])[0]
    assert "missing in the copy" in settings_differ({}, same, ["Payment"])[0]


def reviewed_batch(make_service, fake_tally):
    client = signed_in(TestClient(create_app(make_service(FakeLLM(keyword_mapper(KEYWORDS)), TallyClient(fake_tally.url)))))
    cid = client.post("/companies", json={"name": LIVE}).json()["id"]
    client.put(f"/companies/{cid}/ledgers", json={"ledgers": [{"name": l.name, "group": l.group} for l in LEDGERS]})
    bid = client.post(f"/companies/{cid}/batches", files={"file": ("s.csv", STATEMENT_CSV.encode(), "text/csv")},
                      data={"bank_ledger": "HDFC Bank"}).json()["id"]
    for ln in client.get(f"/batches/{bid}").json()["lines"]:
        client.patch(f"/batches/{bid}/lines/{ln['line_no']}", json={"ledger": ln["ledger"], "reviewer": "CA Mehta"})
    return client, cid, bid


def test_next_free_numbers_are_given_at_the_copy_post_and_kept_for_the_live_post(make_service, fake_tally):
    fake_tally.voucher_numbers = {LIVE: {"Payment": ["1", "2", "CHQ-7"]}, COPY: {"Payment": ["1", "2", "3"]}}
    client, cid, bid = reviewed_batch(make_service, fake_tally)
    batch = client.post(f"/batches/{bid}/post-shadow").json()
    assert batch["status"] == "shadow_posted", batch
    numbers = {ln["line_no"]: (ln["voucher_type"], ln["voucher_number"]) for ln in batch["lines"]}
    # Payments in date order continue after 3 (free in both companies); the Contra series starts at 1.
    assert numbers == {1: ("Payment", "4"), 2: ("Payment", "5"), 3: ("Contra", "1"), 4: ("Payment", "6")}
    copy_post = fake_tally.requests[-1]
    assert "<VOUCHERNUMBER>4</VOUCHERNUMBER>" in copy_post and "<VOUCHERNUMBER>6</VOUCHERNUMBER>" in copy_post
    client.post(f"/batches/{bid}/approve", json={"reviewer": "CA Mehta"})
    batch = client.post(f"/batches/{bid}/post-live", json={"reviewer": "CA Mehta", "confirm": True}).json()
    assert batch["status"] == "posted" and "<VOUCHERNUMBER>5</VOUCHERNUMBER>" in fake_tally.requests[-1]


def test_a_number_taken_in_the_real_books_since_the_copy_post_stops_the_live_post(make_service, fake_tally):
    client, cid, bid = reviewed_batch(make_service, fake_tally)
    client.post(f"/batches/{bid}/post-shadow")
    client.post(f"/batches/{bid}/approve", json={"reviewer": "CA Mehta"})
    fake_tally.voucher_numbers = {LIVE: {"Payment": ["2"]}}  # someone entered Payment 2 in the meantime
    before = len(fake_tally.requests)
    r = client.post(f"/batches/{bid}/post-live", json={"reviewer": "CA Mehta", "confirm": True})
    assert r.status_code == 409 and any("Payment 2 is now taken" in p for p in r.json()["problems"])
    assert not any("<REPORTNAME>Vouchers</REPORTNAME>" in x for x in fake_tally.requests[before:])
    assert client.get(f"/batches/{bid}").json()["status"] == "approved"


def test_a_copy_that_numbers_differently_is_refused(make_service, fake_tally):
    fake_tally.voucher_settings = {COPY: {"Payment": ("Manual", "No")}}
    client, cid, bid = reviewed_batch(make_service, fake_tally)
    before = len(fake_tally.requests)
    r = client.post(f"/batches/{bid}/post-shadow")
    assert r.status_code == 409 and any(p.startswith("Payment: the copy uses Manual") for p in r.json()["problems"])
    assert not any("Import Data" in x for x in fake_tally.requests[before:])  # nothing was written anywhere


def test_automatic_types_are_left_for_tally_to_number(make_service, fake_tally):
    auto = {"Payment": ("Automatic", "No"), "Contra": ("Automatic", "No")}
    fake_tally.voucher_settings = {LIVE: auto, COPY: auto}
    client, cid, bid = reviewed_batch(make_service, fake_tally)
    batch = client.post(f"/batches/{bid}/post-shadow").json()
    assert batch["status"] == "shadow_posted" and all(ln["voucher_number"] is None for ln in batch["lines"])
    assert "<VOUCHERNUMBER>" not in fake_tally.requests[-1]


def test_the_ca_chooses_the_numbering(make_service, fake_tally):
    client, cid, bid = reviewed_batch(make_service, fake_tally)
    choices = {c["choice"]: c["available"] for c in client.get("/voucher-numbering").json()}
    assert choices == {"next_free": True, "batch_pattern": True}  # batch pattern built 2026-11-17
    assert client.get(f"/companies/{cid}").json()["voucher_numbering"] == "next_free"
    assert client.put(f"/companies/{cid}/voucher-numbering", json={"voucher_numbering": "x", "reviewer": "CA"}).status_code == 400
    r = client.put(f"/companies/{cid}/voucher-numbering", json={"voucher_numbering": "next_free", "reviewer": "CA"})
    assert r.status_code == 200 and r.json()["voucher_numbering"] == "next_free"


def test_batch_pattern_numbers(make_service, fake_tally):
    """Built 2026-11-17: the CA's other choice. EL/<batch>/<line> for Manual types, kept for the live post."""
    client, cid, bid = reviewed_batch(make_service, fake_tally)
    r = client.put(f"/companies/{cid}/voucher-numbering", json={"voucher_numbering": "batch_pattern", "reviewer": "CA"})
    assert r.status_code == 200 and r.json()["voucher_numbering"] == "batch_pattern"
    batch = client.post(f"/batches/{bid}/post-shadow").json()
    assert batch["status"] == "shadow_posted", batch
    numbers = {ln["line_no"]: ln["voucher_number"] for ln in batch["lines"]}
    assert numbers == {n: f"EL/{bid}/{n}" for n in (1, 2, 3, 4)}
    assert f"<VOUCHERNUMBER>EL/{bid}/2</VOUCHERNUMBER>" in fake_tally.requests[-1]
    client.post(f"/batches/{bid}/approve", json={"reviewer": "CA Mehta"})
    batch = client.post(f"/batches/{bid}/post-live", json={"reviewer": "CA Mehta", "confirm": True}).json()
    assert batch["status"] == "posted" and f"<VOUCHERNUMBER>EL/{bid}/4</VOUCHERNUMBER>" in fake_tally.requests[-1]


def test_batch_pattern_number_already_used_stops_the_copy_post(make_service, fake_tally):
    client, cid, bid = reviewed_batch(make_service, fake_tally)
    client.put(f"/companies/{cid}/voucher-numbering", json={"voucher_numbering": "batch_pattern", "reviewer": "CA"})
    fake_tally.voucher_numbers = {COPY: {"Payment": [f"EL/{bid}/2"]}}  # e.g. a store that was reset
    before = len(fake_tally.requests)
    r = client.post(f"/batches/{bid}/post-shadow")
    assert r.status_code == 409 and any(f"Payment EL/{bid}/2 is already used" in p for p in r.json()["problems"])
    assert not any("Import Data" in x for x in fake_tally.requests[before:])
