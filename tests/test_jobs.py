from conftest import signed_in
"""Step 2 of the 2026-11-16 plan: the model works a Tally import sheet into the copy company with nobody in between;
the CA reviews and approves; the same entries go to the real books, checked against the real books first."""
import openpyxl
from fastapi.testclient import TestClient

from ca_ai.api import create_app
from ca_ai.jobs import Jobs
from ca_ai.llm import ChatReply
from ca_ai.tally import TallyClient

LIVE, COPY = "Example Traders Pvt Ltd", "Example Traders Pvt Ltd (Shadow)"


class ScriptedModel:
    """Stands in for Ministral: replies with the tool calls it is given, one reply at a time, then a final line."""

    model = "scripted-model"

    def __init__(self, replies):
        self.replies = list(replies)
        self.calls = 0

    def chat(self, messages, **kwargs):
        self.calls += 1
        if not self.replies:
            return ChatReply("Done: created what the sheet holds.")
        return ChatReply("", [{"function": {"name": name, "arguments": args}} for name, args in self.replies.pop(0)])


def sheet(path, header, rows):
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.append(header)
    for row in rows:
        ws.append(row)
    wb.save(path)
    return path


def make(make_service, fake_tally, replies):
    svc = make_service(None, TallyClient(fake_tally.url))
    jobs = Jobs(svc, llm_factory=lambda: ScriptedModel(replies))
    client = signed_in(TestClient(create_app(svc, jobs)))
    cid = client.post("/companies", json={"name": LIVE}).json()["id"]
    return svc, jobs, client, cid


def test_a_ledger_sheet_goes_to_the_copy_then_to_the_real_books_after_approval(make_service, fake_tally, tmp_path):
    path = sheet(tmp_path / "ledgers.xlsx", ["Name", "Under"],
                 [["Alpha Traders", "Sundry Debtors"], ["Beta Suppliers", "Sundry Creditors"]])
    replies = [[("create_ledger", {"name": "Alpha Traders", "group": "Sundry Debtors"}),
                ("create_ledger", {"name": "Beta Suppliers", "group": "Sundry Creditors"})]]
    svc, jobs, client, cid = make(make_service, fake_tally, replies)
    job_id = jobs.start(cid, path)
    view = jobs.run(job_id, path)
    assert view["status"] == "copy_posted" and view["summary"]["ledgers_in_copy"] == 2
    creates = [r for r in fake_tally.requests if "<REPORTNAME>All Masters</REPORTNAME>" in r]
    assert len(creates) == 2 and all(f"<SVCURRENTCOMPANY>{COPY}</SVCURRENTCOMPANY>" in r for r in creates)
    tool_calls = [e for e in client.get("/audit", params={"limit": 1000}).json() if e["action"] == "tool_call"]
    assert len(tool_calls) == 2 and tool_calls[0]["actor"] == "ai"  # every tool call is in the audit log

    # Nothing reaches the real books before the CA approves and confirms.
    assert client.post(f"/jobs/{job_id}/post-live", json={"reviewer": "CA Mehta", "confirm": True}).status_code == 409
    assert client.post(f"/jobs/{job_id}/approve", json={"reviewer": "CA Mehta"}).json()["status"] == "approved"
    assert client.post(f"/jobs/{job_id}/post-live", json={"reviewer": "CA Mehta"}).status_code == 400
    before = len(fake_tally.requests)
    view = client.post(f"/jobs/{job_id}/post-live", json={"reviewer": "CA Mehta", "confirm": True}).json()
    assert view["status"] == "posted" and view["live_result"]["posted"] == 2
    live = [r for r in fake_tally.requests[before:] if "<REPORTNAME>All Masters</REPORTNAME>" in r]
    assert len(live) == 2 and all(f"<SVCURRENTCOMPANY>{LIVE}</SVCURRENTCOMPANY>" in r and 'ACTION="Create"' in r
                                  for r in live)
    assert client.get("/audit/verify").json()["ok"]


def test_the_real_books_are_checked_again_before_anything_goes_live(make_service, fake_tally, tmp_path):
    path = sheet(tmp_path / "vouchers.xlsx",
                 ["Voucher Date", "Voucher Type Name", "Voucher Number", "Ledger Name", "Ledger Amount",
                  "Ledger Amount Dr/Cr"],
                 [["2023-05-01", "Payment", "7", "Shah Brothers", 100, "Dr"], [None, None, None, "Cash", 100, "Cr"],
                  ["2023-05-02", "Payment", "8", "Cash", 50, "Cr"], [None, None, None, "Office Rent", 50, "Dr"]])
    # The copy has neither party; the real books hold Shah Brothers under another group, and Payment 8 already.
    fake_tally.ledger_exports = {COPY: [("Cash", "Cash-in-Hand")],
                                 LIVE: [("Cash", "Cash-in-Hand"), ("Shah Brothers", "Sundry Debtors")]}
    fake_tally.voucher_numbers = {LIVE: {"Payment": ["8"]}}
    entries = lambda a, b: [{"ledger": a[0], "amount": a[1], "side": "Dr"}, {"ledger": b[0], "amount": b[1], "side": "Cr"}]
    replies = [[("create_ledger", {"name": "Shah Brothers", "group": "Sundry Creditors"}),
                ("create_ledger", {"name": "Office Rent", "group": "Indirect Expenses"})],
               [("create_voucher", {"date": "2023-05-01", "voucher_type": "Payment", "number": "7",
                                    "entries": entries(("Shah Brothers", "100"), ("Cash", "100"))}),
                ("create_voucher", {"date": "2023-05-02", "voucher_type": "Payment", "number": "8",
                                    "entries": entries(("Office Rent", "50"), ("Cash", "50"))})]]
    svc, jobs, client, cid = make(make_service, fake_tally, replies)
    job_id = jobs.start(cid, path)
    view = jobs.run(job_id, path)
    # The fake copy keeps showing only Cash, so the vouchers' ledgers look missing there: the tool refuses them.
    # Teach the fake copy the two new ledgers and run the vouchers again, as Tally would hold them after creation.
    assert view["summary"]["ledgers_in_copy"] == 2
    fake_tally.ledger_exports[COPY] += [("Shah Brothers", "Sundry Creditors"), ("Office Rent", "Indirect Expenses")]
    job_id = jobs.start(cid, path)
    jobs.llm_factory = lambda: ScriptedModel(replies[1:])
    view = jobs.run(job_id, path)
    assert view["summary"]["vouchers_in_copy"] == 2, view
    jobs.approve(job_id, "CA Mehta")
    view = jobs.post_live(job_id, "CA Mehta", confirm=True)
    items = {i["label"]: i for i in view["live_result"]["items"]}
    held = [i for i in view["live_result"]["items"] if i["status"] == "held"]
    assert len(held) == 2 and view["live_result"]["posted"] == 0
    # Shah Brothers was made in an earlier job; the real books hold it under another group, so its voucher waits.
    assert any("Shah Brothers is under 'Sundry Debtors' in the real books" in i["reason"] for i in held)
    assert any("Payment 8 is already in the company" in i["reason"] for i in held)  # its number is taken there
    assert view["status"] == "posted"  # nothing refused by Tally; the held ones wait for the CA
    assert items


def test_a_model_that_stops_answering_fails_the_job_cleanly(make_service, fake_tally, tmp_path):
    from ca_ai.llm import LLMError

    class DeadModel:
        model = "dead"

        def chat(self, *a, **k):
            raise LLMError("can't reach Ollama")

    path = sheet(tmp_path / "l.xlsx", ["Name", "Under"], [["Alpha Traders", "Sundry Debtors"]])
    svc = make_service(None, TallyClient(fake_tally.url))
    jobs = Jobs(svc, llm_factory=lambda: DeadModel())
    jobs_ = jobs
    from ca_ai.bench import model_agent
    model_agent.RecordingLLM.RETRY_WAITS = ()  # don't wait between retries in a test
    cid = svc.create_company(LIVE)["id"]
    job_id = jobs_.start(cid, path)
    try:
        jobs_.run(job_id, path)
        raise AssertionError("the job should fail")
    except RuntimeError:
        pass
    view = jobs_.view(job_id)
    assert view["status"] == "failed" and "stopped answering" in view["error"]
    assert not any("Import Data" in r for r in fake_tally.requests)
