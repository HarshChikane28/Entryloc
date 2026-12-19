"""Test helpers: a scripted stand-in for the model and a fake TallyPrime XML server on localhost."""
from __future__ import annotations

import json
import re
import socket
import threading
from decimal import Decimal
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from ca_ai.audit import AuditLog
from ca_ai.config import Settings
from ca_ai.ledgers import Ledger
from ca_ai.llm import ChatReply
from ca_ai.service import Service
from ca_ai.store import Store

LEDGERS = [
    Ledger("HDFC Bank", "Bank Accounts"),
    Ledger("Cash", "Cash-in-Hand"),
    Ledger("Electricity Charges", "Indirect Expenses"),
    Ledger("Salaries", "Indirect Expenses"),
    Ledger("Telephone Expenses", "Indirect Expenses"),
    Ledger("Office Expenses", "Indirect Expenses"),
    Ledger("Bank Charges", "Indirect Expenses"),
    Ledger("Shah Metals (Sundry Creditors)", "Sundry Creditors"),
    Ledger("Ravi Textiles (Sundry Debtors)", "Sundry Debtors"),
    Ledger("Suspense", "Suspense A/c"),
]

# Dates on the 1st, 2nd and last day of the month, as TallyPrime's educational mode requires.
STATEMENT_CSV = """Statement of account,,,,,
Account No: XXXX1234,,,,,
Date,Narration,Chq./Ref.No.,Withdrawal Amt.,Deposit Amt.,Closing Balance
01/10/2026,OPENING BALANCE,,,,"2,00,000.00"
01/10/2026,UPI-STATE POWER-ELEC BILL,,"4,320.00",,"1,95,680.00"
02/10/2026,NEFT-SALARY NOV26-PRIYA DESAI,N123,"42,000.00",,"1,53,680.00"
02/10/2026,ATM WDL-ANDHERI W,,"10,000.00",,"1,43,680.00"
31/10/2026,NEFT-SHAH METALS-INV 2231,,"1,18,000.00",,"25,680.00"
"""


class FakeLLM:
    """Answers with a function of (messages, schema, tools); records every call."""

    model = "fake-model"

    def __init__(self, handler):
        self.handler = handler
        self.calls: list[dict] = []

    def chat(self, messages, *, schema=None, tools=None, max_tokens=512):
        self.calls.append({"messages": messages, "schema": schema, "tools": tools})
        out = self.handler(messages, schema, tools)
        if isinstance(out, ChatReply):
            return out
        return ChatReply(json.dumps(out) if isinstance(out, dict) else str(out))


def keyword_mapper(rules: dict[str, str]):
    """A fake model for mapping: picks a ledger by keyword in the line, otherwise asks the CA."""
    def handler(messages, schema, tools):
        line = messages[-1]["content"].split("Line to map:")[-1].upper()
        for word, ledger in rules.items():
            if word in line:
                return {"ledger": ledger, "reason": f"the narration mentions {word.lower()}"}
        return {"ledger": "ASK CA", "reason": "not clear from the narration"}
    return handler


IMPORT_RESULT = ("<ENVELOPE><HEADER><VERSION>1</VERSION><STATUS>1</STATUS></HEADER><BODY><DATA><IMPORTRESULT>"
                 "<CREATED>{created}</CREATED><ALTERED>0</ALTERED><DELETED>0</DELETED><LASTVCHID>0</LASTVCHID>"
                 "<LASTMID>0</LASTMID><COMBINED>0</COMBINED><IGNORED>0</IGNORED><ERRORS>{errors}</ERRORS>"
                 "<CANCELLED>0</CANCELLED></IMPORTRESULT>{extra}</DATA></BODY></ENVELOPE>")
LEDGER_EXPORT = ("<ENVELOPE><BODY><DATA><COLLECTION>"
                 '<LEDGER NAME="HDFC Bank" RESERVEDNAME=""><PARENT>Bank Accounts</PARENT></LEDGER>'
                 '<LEDGER NAME="Shah &amp; Sons" RESERVEDNAME=""><PARENT>Sundry Creditors&#4;</PARENT></LEDGER>'
                 '<LEDGER NAME="Cash" RESERVEDNAME="Cash"><PARENT>Cash-in-Hand</PARENT></LEDGER>'
                 "</COLLECTION></DATA></BODY></ENVELOPE>")


COMPANY_EXPORT = ("<ENVELOPE><BODY><DATA><COLLECTION>"
                  '<COMPANY NAME="Example Traders Pvt Ltd"><BOOKSFROM>20230401</BOOKSFROM></COMPANY>'
                  '<COMPANY NAME="Example Traders Pvt Ltd (Shadow)"><BOOKSFROM>20230401</BOOKSFROM></COMPANY>'
                  "</COLLECTION></DATA></BODY></ENVELOPE>")


def _audit_request(body: str) -> bool:
    return any(k in body for k in ("<ID>CaAiJtCompany</ID>", "<ID>CaAiJtGroups</ID>", "<ID>CaAiJtVchTypes</ID>",
                                    "<ID>CaAiJtLedgers</ID>", "<REPORTNAME>Day Book</REPORTNAME>",
                                    "<REPORTNAME>Trial Balance</REPORTNAME>"))


def _tally_date(body: str, tag: str) -> str | None:
    m = re.search(rf"<{tag}>(\d{{8}})</{tag}>", body)
    return m[1] if m else None


def _e(text: str) -> str:
    import html
    return html.escape(text, quote=True)


def _audit_answer(books: dict, body: str) -> str:
    """A pretend company for audit-mode reads. books: company, starting_from, vouchers_xml, groups, vtypes,
    ledgers [(name, parent, opening in Tally's sign)], hide {master ids the Day Book leaves out}, non_accounting {types}."""
    import xml.etree.ElementTree as ET
    wrap = "<ENVELOPE><BODY><DATA><COLLECTION>{}</COLLECTION></DATA></BODY></ENVELOPE>"
    if "<ID>CaAiJtCompany</ID>" in body:
        return wrap.format(f'<COMPANY NAME="{books["company"]}"><BOOKSFROM>{books["starting_from"]}</BOOKSFROM>'
                           f'<STARTINGFROM>{books["starting_from"]}</STARTINGFROM></COMPANY>')
    if "<ID>CaAiJtGroups</ID>" in body:
        return wrap.format("".join(f'<GROUP NAME="{_e(n)}"><PARENT>{_e(p)}</PARENT></GROUP>' for n, p in books["groups"].items()))
    if "<ID>CaAiJtVchTypes</ID>" in body:
        return wrap.format("".join(f'<VOUCHERTYPE NAME="{_e(n)}"><PARENT>{_e(p)}</PARENT></VOUCHERTYPE>' for n, p in books["vtypes"].items()))
    root = ET.fromstring(books["vouchers_xml"])
    vouchers = list(root.iter("VOUCHER"))
    to = _tally_date(body, "SVTODATE") or "99999999"
    if "<ID>CaAiJtLedgers</ID>" in body:
        # What TallyPrime hung on (probe 2026-12-18): a period-bounded Ledger collection fetching CLOSINGBALANCE. The
        # fake refuses it loudly so a regression can't pass; the safe request has no period and no balances at all.
        assert "BALANCE" not in body, "never ask TallyPrime for ledger balances in a collection"
        assert "SVFROMDATE" not in body and "SVTODATE" not in body, "never send a period with a Ledger collection"
        return wrap.format("".join(f'<LEDGER NAME="{_e(n)}"><PARENT>{_e(p)}</PARENT></LEDGER>' for n, p, _ in books["ledgers"]))
    if "<REPORTNAME>Trial Balance</REPORTNAME>" in body:
        frm_ = _tally_date(body, "SVFROMDATE") or "00000000"

        def total(name: str, before: bool) -> Decimal:
            bal = next((Decimal(str(o)) for n, _, o in books["ledgers"] if n == name), Decimal(0))
            for v in vouchers:  # the books themselves: the Day Book's `hide` list doesn't touch the trial balance
                vt = v.findtext("VOUCHERTYPENAME")
                d = v.findtext("DATE") or ""
                if (d >= frm_ if before else d > to) or vt in books.get("non_accounting", ()) \
                        or v.findtext("ISCANCELLED") == "Yes" or v.findtext("ISOPTIONAL") == "Yes":
                    continue
                for e in v.findall("ALLLEDGERENTRIES.LIST"):
                    if e.findtext("LEDGERNAME") == name:
                        bal += Decimal(e.findtext("AMOUNT"))
            return bal

        def col(tag: str, value: Decimal, debit: bool) -> str:
            shown = value if (value < 0) == debit and value != 0 else Decimal(0)
            return f"<{tag}><{tag}A>{shown:.2f}</{tag}A></{tag}>"
        out = []
        if books.get("tb_answer"):  # a canned answer, e.g. the real group-wise one a TallyPrime gave
            return books["tb_answer"]
        for g in books["groups"]:  # group subtotals sit among the ledger rows, as in the real report
            if g not in {n for n, _, _ in books["ledgers"]}:
                out.append(f"<DSPACCNAME><DSPDISPNAME>{_e(g)}</DSPDISPNAME></DSPACCNAME><DSPACCINFO>"
                           f"{col('DSPCLDRAMT', Decimal(-9), True)}{col('DSPCLCRAMT', Decimal(7), False)}</DSPACCINFO>")
        for n, _, _ in books["ledgers"]:
            o, c = total(n, True), total(n, False)
            out.append(f"<DSPACCNAME><DSPDISPNAME>{_e(n)}</DSPDISPNAME></DSPACCNAME><DSPACCINFO>"
                       f"{col('DSPOPDRAMT', o, True)}{col('DSPOPCRAMT', o, False)}"
                       f"{col('DSPCLDRAMT', c, True)}{col('DSPCLCRAMT', c, False)}</DSPACCINFO>")
        return "<ENVELOPE>" + "".join(out) + "</ENVELOPE>"
    frm = _tally_date(body, "SVFROMDATE") or "00000000"
    out = []
    for v in vouchers:
        if frm <= (v.findtext("DATE") or "") <= to and v.findtext("MASTERID") not in books.get("hide", ()):
            out.append(ET.tostring(v, encoding="unicode"))
    return "<ENVELOPE><BODY><DATA><TALLYMESSAGE>" + "".join(out) + "</TALLYMESSAGE></DATA></BODY></ENVELOPE>"


class _FakeTallyHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        self._send("<RESPONSE>TallyPrime Server is Running</RESPONSE>")

    def do_POST(self):
        body = self.rfile.read(int(self.headers.get("Content-Length", 0))).decode("utf-8")
        self.server.requests.append(body)
        company = (re.search(r"<SVCURRENTCOMPANY>(.*?)</SVCURRENTCOMPANY>", body) or [None, ""])[1]
        books = getattr(self.server, "audit_books", None)
        if books is not None and _audit_request(body):  # audit mode reads: Day Book, ledger balances, groups, voucher types
            return self._send(_audit_answer(books, body))
        if "<TYPE>VoucherType</TYPE>" in body:  # numbering settings: Manual + prevent duplicates, unless changed
            settings = self.server.voucher_settings.get(company, {})
            xml = "<ENVELOPE><BODY><DATA><COLLECTION>" + "".join(
                f'<VOUCHERTYPE NAME="{vt}"><VOUCHERNUMBERSERIES.LIST><NAME>Default</NAME>'
                f"<NUMBERINGMETHOD>{settings.get(vt, ('Manual', 'Yes'))[0]}</NUMBERINGMETHOD>"
                f"<PREVENTDUPLICATES>{settings.get(vt, ('Manual', 'Yes'))[1]}</PREVENTDUPLICATES>"
                "</VOUCHERNUMBERSERIES.LIST></VOUCHERTYPE>" for vt in ("Payment", "Receipt", "Contra", "Journal")
            ) + "</COLLECTION></DATA></BODY></ENVELOPE>"
        elif "<REPORTNAME>Voucher Register</REPORTNAME>" in body:  # numbers already used
            vt = re.search(r"<VOUCHERTYPENAME>(.*?)</VOUCHERTYPENAME>", body)[1]
            used = self.server.voucher_numbers.get(company, {}).get(vt, [])
            xml = "<ENVELOPE>" + "".join(f"<VOUCHER><VOUCHERTYPENAME>{vt}</VOUCHERTYPENAME>"
                                          f"<VOUCHERNUMBER>{n}</VOUCHERNUMBER></VOUCHER>" for n in used) + "</ENVELOPE>"
        elif "<REPORTNAME>All Masters</REPORTNAME>" in body:  # ledger creation
            if "Refused Ledger" in body:
                xml = IMPORT_RESULT.format(created=0, errors=1,
                                           extra="<LINEERROR>Could not set &apos;GSTIN&apos;</LINEERROR>")
            else:
                xml = IMPORT_RESULT.format(created=body.count("<LEDGER "), errors=0, extra="")
        elif "<TYPE>Company</TYPE>" in body:  # the open companies: server.loaded_companies, or the default pair
            xml = ("<ENVELOPE><BODY><DATA><COLLECTION>" + "".join(
                f'<COMPANY NAME="{n}"><BOOKSFROM>20230401</BOOKSFROM></COMPANY>'
                for n in self.server.loaded_companies) + "</COLLECTION></DATA></BODY></ENVELOPE>"
                   if self.server.loaded_companies is not None else COMPANY_EXPORT)
        elif "<TALLYREQUEST>Import Data</TALLYREQUEST>" in body:
            if "Missing Ledger" in body:
                xml = IMPORT_RESULT.format(created=0, errors=1,
                                           extra="<LINEERROR>Ledger &apos;Missing Ledger&apos; does not exist!</LINEERROR>")
            else:
                xml = IMPORT_RESULT.format(created=body.count("<VOUCHER "), errors=0, extra="")
        elif company in self.server.ledger_exports:  # a company-specific ledger list
            xml = "<ENVELOPE><BODY><DATA><COLLECTION>" + "".join(
                f'<LEDGER NAME="{name}"><PARENT>{group}</PARENT></LEDGER>'
                for name, group in self.server.ledger_exports[company]) + "</COLLECTION></DATA></BODY></ENVELOPE>"
        else:
            xml = LEDGER_EXPORT
        self._send(xml)

    def _send(self, text: str):
        data = text.encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/xml; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *args):
        pass


@pytest.fixture
def fake_tally():
    server = ThreadingHTTPServer(("127.0.0.1", 0), _FakeTallyHandler)
    server.requests = []
    server.voucher_settings = {}  # {company: {voucher type: (method, prevent duplicates)}}
    server.voucher_numbers = {}   # {company: {voucher type: [numbers already used]}}
    server.loaded_companies = None  # None: the default pair (COMPANY_EXPORT); or a list of open company names
    server.audit_books = None    # a dict (see _audit_answer) to answer audit-mode reads
    server.ledger_exports = {}   # {company: [(ledger, group)]}; others get LEDGER_EXPORT
    server.url = f"http://127.0.0.1:{server.server_address[1]}"
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield server
    server.shutdown()
    server.server_close()


@pytest.fixture
def make_service(tmp_path):
    def make(llm=None, tally=None, educational_mode=True, tool_examples=()):
        settings = Settings(data_dir=tmp_path, tally_educational_mode=educational_mode)
        svc = Service(settings, Store(settings.db_path), AuditLog(settings.audit_path), llm, tally, tool_examples)
        svc.quickbooks = _no_quickbooks  # tests never touch the QuickBooks connection on this PC
        svc.quickbooks_oauth = lambda: _no_quickbooks("(sign-in)")
        svc.open_browser = lambda url: None
        return svc
    return make


def _no_quickbooks(realm_id):
    from ca_ai.quickbooks import QuickBooksError
    raise QuickBooksError(f"QuickBooks company {realm_id} isn't connected (test)")


_LOOPBACK = {"127.0.0.1", "localhost", "::1"}


@pytest.fixture(autouse=True)
def _no_network(monkeypatch):
    """No test may reach a machine other than this one: the fake servers on 127.0.0.1 are the only allowed peers."""
    real_connect = socket.create_connection
    real_urlopen = urllib.request.urlopen

    def connect(address, *args, **kwargs):
        if address[0] not in _LOOPBACK:
            raise RuntimeError(f"test tried to open a connection to {address[0]}, which is not this PC")
        return real_connect(address, *args, **kwargs)

    def urlopen(url, *args, **kwargs):
        target = url.full_url if hasattr(url, "full_url") else str(url)
        host = urllib.request.urlparse(target).hostname
        if host not in _LOOPBACK:
            raise RuntimeError(f"test tried to fetch {target}, which is not on this PC")
        return real_urlopen(url, *args, **kwargs)

    monkeypatch.setattr(socket, "create_connection", connect)
    monkeypatch.setattr(urllib.request, "urlopen", urlopen)


TEST_USER = {"username": "tester", "display_name": "CA Tester", "password": "a-long-test-password"}


def signed_in(client, user: dict = TEST_USER):
    """The API needs a signed-in user: create the first user (or sign in) and send its session with every request."""
    status = client.get("/auth/status").json()
    r = client.post("/auth/login" if status["has_users"] else "/auth/setup",
                    json=user if not status["has_users"] else {"username": user["username"], "password": user["password"]})
    assert r.status_code in (200, 201), r.text
    client.headers["Authorization"] = f"Bearer {r.json()['token']}"
    return client
