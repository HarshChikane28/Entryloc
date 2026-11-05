"""Test helpers: a scripted stand-in for the model and a fake TallyPrime XML server on localhost."""
from __future__ import annotations

import json
import threading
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


class _FakeTallyHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        self._send("<RESPONSE>TallyPrime Server is Running</RESPONSE>")

    def do_POST(self):
        body = self.rfile.read(int(self.headers.get("Content-Length", 0))).decode("utf-8")
        self.server.requests.append(body)
        if "<TALLYREQUEST>Import Data</TALLYREQUEST>" in body:
            if "Missing Ledger" in body:
                xml = IMPORT_RESULT.format(created=0, errors=1,
                                           extra="<LINEERROR>Ledger &apos;Missing Ledger&apos; does not exist!</LINEERROR>")
            else:
                xml = IMPORT_RESULT.format(created=body.count("<VOUCHER "), errors=0, extra="")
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
        return Service(settings, Store(settings.db_path), AuditLog(settings.audit_path), llm, tally, tool_examples)
    return make
