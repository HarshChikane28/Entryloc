"""QuickBooks Online connector (started 2026-11-18; Harsh: "start with the building part").

How sign-in works (Intuit's OAuth 2.0): Entryloc opens Intuit's own sign-in page in the browser; the user signs in
there, picks the company and clicks Connect; Intuit sends a one-time code and the company id (realmId) back to
http://localhost; Entryloc swaps the code for an access token (about 1 hour) and a refresh token (100 days, renewed on
use, 5-year cap; its value changes, so the newest is always saved). Entryloc never sees the user's password.

Rules this module keeps (Intuit Developer Terms of Service, 2026-11-12, read 2026-11-18):
- Only Entryloc's own registered app keys, from a local file the developer creates. Never a user's credentials or
  tokens (section 3.1(i)). Token values are never printed or logged.
- QuickBooks data must never train or fine-tune a model (3.1(e)), so nothing here feeds the teaching export.
- Network: HTTPS to Intuit's own hosts only, no proxies, no redirects. Everything else stays on this PC.
- Sandbox only for now: production companies are refused until Harsh decides (production keys need Intuit's review,
  an HTTPS redirect and the cloud-books wording decision).

Entries are written as Journal Entries (one debit/credit line per Entryloc entry), checked before sending: balanced,
accounts exist and are active, no Accounts Receivable/Payable line without a customer or supplier, the document
number unused. After posting, the entry is read back and compared.
"""
from __future__ import annotations

import base64
import json
import os
import secrets
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
import webbrowser
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Callable, Sequence

from .vouchers import Voucher

AUTH_URL = "https://appcenter.intuit.com/connect/oauth2"  # opened in the user's browser, never called by code
TOKEN_URL = "https://oauth.platform.intuit.com/oauth2/v1/tokens/bearer"
REVOKE_URL = "https://developer.api.intuit.com/v2/oauth2/tokens/revoke"
API_BASE = {"sandbox": "https://sandbox-quickbooks.api.intuit.com", "production": "https://quickbooks.api.intuit.com"}
SCOPE = "com.intuit.quickbooks.accounting"
MINOR_VERSION = "75"
ALLOWED_HOSTS = {"oauth.platform.intuit.com", "developer.api.intuit.com", "sandbox-quickbooks.api.intuit.com",
                 "quickbooks.api.intuit.com"}
ENVIRONMENTS_ALLOWED = {"sandbox"}  # production: not until Harsh decides
DEFAULT_REDIRECT = "http://localhost:8766/quickbooks/callback"
# The redirect Intuit's Quick Start sets up. Intuit's page receives the code; the user pastes that address into Entryloc.
INTUIT_PLAYGROUND_REDIRECT = "https://developer.intuit.com/app/developer/quickstart"
DOC_NUMBER_MAX = 21  # QuickBooks' limit for DocNumber
ACCOUNT_TYPES = ["Bank", "Other Current Asset", "Fixed Asset", "Other Asset", "Accounts Receivable", "Equity",
                 "Expense", "Other Expense", "Cost of Goods Sold", "Accounts Payable", "Credit Card",
                 "Long Term Liability", "Other Current Liability", "Income", "Other Income"]
NEEDS_PARTY = {"Accounts Receivable": "Customer", "Accounts Payable": "Vendor"}


RECONNECT = ("Connect it again: in Entryloc, Clients, Add client, Connect a QuickBooks company "
             "(or run: python -m ca_ai qb connect)")


class QuickBooksError(RuntimeError):
    def __init__(self, message: str, problems: Sequence[str] = ()):
        super().__init__(message)
        self.problems = list(problems)


class EgressBlocked(QuickBooksError):
    """Code tried to reach a host that isn't one of Intuit's."""


def require_intuit(url: str) -> str:
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme != "https" or parsed.hostname not in ALLOWED_HOSTS:
        raise EgressBlocked(f"{url!r} is not one of Intuit's HTTPS hosts; QuickBooks calls may only go there")
    return url


class _NoRedirects(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirects())

# transport(method, url, headers, body) -> (status, body bytes). Swapped for a fake in tests.
Transport = Callable[[str, str, dict, bytes | None], tuple[int, bytes]]


def https_transport(method: str, url: str, headers: dict, body: bytes | None) -> tuple[int, bytes]:
    req = urllib.request.Request(require_intuit(url), data=body, headers=headers, method=method)
    try:
        with _OPENER.open(req, timeout=60) as resp:
            return resp.status, resp.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()
    except urllib.error.URLError as e:
        raise QuickBooksError(f"can't reach Intuit: {e.reason}") from None


# ---------- app keys and tokens (local files, never printed) ----------

def home_dir() -> Path:
    return Path(os.environ.get("ENTRYLOC_HOME", Path.home() / ".entryloc"))


@dataclass
class AppKeys:
    client_id: str
    client_secret: str
    environment: str = "sandbox"
    redirect_uri: str = DEFAULT_REDIRECT

    def __repr__(self) -> str:  # never show the secret
        return f"AppKeys(environment={self.environment!r}, redirect_uri={self.redirect_uri!r})"

    @classmethod
    def load(cls, path: Path | None = None) -> "AppKeys":
        """Environment variables first (ENTRYLOC_QB_CLIENT_ID, ENTRYLOC_QB_CLIENT_SECRET, optional
        ENTRYLOC_QB_ENVIRONMENT and ENTRYLOC_QB_REDIRECT_URI), else the local file."""
        cid, secret = os.environ.get("ENTRYLOC_QB_CLIENT_ID"), os.environ.get("ENTRYLOC_QB_CLIENT_SECRET")
        if cid and secret:
            keys = cls(cid, secret, os.environ.get("ENTRYLOC_QB_ENVIRONMENT", "sandbox"),
                       os.environ.get("ENTRYLOC_QB_REDIRECT_URI", DEFAULT_REDIRECT))
            keys.check()
            return keys
        path = path or home_dir() / "quickbooks-app.json"
        if not path.exists():
            raise QuickBooksError(
                f"no QuickBooks app keys at {path}", [
                    "Create the file yourself with the development keys from your Intuit developer app:",
                    '{"client_id": "...", "client_secret": "...", "environment": "sandbox", '
                    f'"redirect_uri": "{DEFAULT_REDIRECT}"}}',
                    f"and add {DEFAULT_REDIRECT} as a redirect URI in the app's Development settings."])
        data = json.loads(path.read_text(encoding="utf-8"))
        keys = cls(data["client_id"], data["client_secret"], data.get("environment", "sandbox"),
                   data.get("redirect_uri", DEFAULT_REDIRECT))
        keys.check()
        return keys

    def check(self) -> None:
        if self.environment not in API_BASE:
            raise QuickBooksError(f"environment must be sandbox or production, not {self.environment!r}")
        if self.environment not in ENVIRONMENTS_ALLOWED:
            raise QuickBooksError("production QuickBooks companies are not enabled yet; use sandbox keys", [
                "Production needs Intuit's app review, an HTTPS redirect, and Harsh's decision on cloud books."])
        if not (self.catches_locally or self.redirect_uri == INTUIT_PLAYGROUND_REDIRECT):
            raise QuickBooksError("the redirect URI must be on this PC (http://localhost:…) or Intuit's own Quick Start "
                                  f"page ({INTUIT_PLAYGROUND_REDIRECT})")

    @property
    def catches_locally(self) -> bool:
        """True: Entryloc catches Intuit's redirect itself. False: the user pastes the address from the browser."""
        return urllib.parse.urlparse(self.redirect_uri).hostname in ("localhost", "127.0.0.1")


class TokenStore:
    """Tokens per company (realmId), in a local file. Always keeps the newest refresh token."""

    def __init__(self, path: Path | None = None):
        self.path = path or home_dir() / "quickbooks-tokens.json"

    def _read(self) -> dict:
        return json.loads(self.path.read_text(encoding="utf-8")) if self.path.exists() else {}

    def _write(self, data: dict) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, indent=2), encoding="utf-8")
        tmp.replace(self.path)

    def get(self, realm_id: str) -> dict | None:
        return self._read().get(realm_id)

    def save(self, realm_id: str, environment: str, answer: dict, now: float | None = None) -> None:
        now = time.time() if now is None else now
        data = self._read()
        old = data.get(realm_id, {})
        data[realm_id] = {
            "environment": environment,
            "access_token": answer["access_token"],
            "access_expires_at": now + int(answer.get("expires_in", 3600)),
            "refresh_token": answer["refresh_token"],
            "refresh_expires_at": now + int(answer.get("x_refresh_token_expires_in", 100 * 86400)),
            "connected_at": old.get("connected_at", now),
        }
        self._write(data)

    def remove(self, realm_id: str) -> None:
        data = self._read()
        if data.pop(realm_id, None) is not None:
            self._write(data)

    def status(self) -> list[dict]:
        """What's connected and when the tokens expire. No token values."""
        now = time.time()
        return [{"realm_id": r, "environment": t["environment"],
                 "access_valid_for_min": max(0, int((t["access_expires_at"] - now) / 60)),
                 "refresh_valid_for_days": max(0, int((t["refresh_expires_at"] - now) / 86400))}
                for r, t in self._read().items()]


class OAuth:
    def __init__(self, keys: AppKeys, store: TokenStore, transport: Transport = https_transport):
        keys.check()
        self.keys, self.store, self.transport = keys, store, transport

    def authorize_url(self, state: str) -> str:
        q = {"client_id": self.keys.client_id, "response_type": "code", "scope": SCOPE,
             "redirect_uri": self.keys.redirect_uri, "state": state}
        return f"{AUTH_URL}?{urllib.parse.urlencode(q)}"

    def _token_call(self, form: dict) -> dict:
        basic = base64.b64encode(f"{self.keys.client_id}:{self.keys.client_secret}".encode()).decode()
        headers = {"Authorization": f"Basic {basic}", "Accept": "application/json",
                   "Content-Type": "application/x-www-form-urlencoded"}
        status, body = self.transport("POST", TOKEN_URL, headers, urllib.parse.urlencode(form).encode())
        if status != 200:
            raise QuickBooksError(f"Intuit refused the token request ({status})", [_error_text(body)])
        return json.loads(body)

    def finish(self, code: str, realm_id: str) -> None:
        answer = self._token_call({"grant_type": "authorization_code", "code": code,
                                   "redirect_uri": self.keys.redirect_uri})
        self.store.save(realm_id, self.keys.environment, answer)

    def access_token(self, realm_id: str, force_refresh: bool = False) -> str:
        tok = self.store.get(realm_id)
        if not tok:
            raise QuickBooksError(f"company {realm_id} isn't connected", [RECONNECT])
        if tok["environment"] != self.keys.environment:
            raise QuickBooksError(f"company {realm_id} was connected with {tok['environment']} keys")
        if not force_refresh and tok["access_expires_at"] - time.time() > 120:
            return tok["access_token"]
        if tok["refresh_expires_at"] <= time.time():
            raise QuickBooksError("the QuickBooks connection has expired", [RECONNECT])
        answer = self._token_call({"grant_type": "refresh_token", "refresh_token": tok["refresh_token"]})
        self.store.save(realm_id, self.keys.environment, answer)
        return answer["access_token"]

    def disconnect(self, realm_id: str) -> None:
        tok = self.store.get(realm_id)
        if tok:
            basic = base64.b64encode(f"{self.keys.client_id}:{self.keys.client_secret}".encode()).decode()
            headers = {"Authorization": f"Basic {basic}", "Accept": "application/json",
                       "Content-Type": "application/json"}
            self.transport("POST", REVOKE_URL, headers, json.dumps({"token": tok["refresh_token"]}).encode())
        self.store.remove(realm_id)


def connect_in_browser(oauth: OAuth, timeout_s: int = 300, open_browser: Callable[[str], object] = webbrowser.open
                       ) -> str:
    """Opens Intuit's sign-in page, waits for the redirect to this PC, saves the tokens. Returns the realmId."""
    state = secrets.token_urlsafe(24)
    parsed = urllib.parse.urlparse(oauth.keys.redirect_uri)
    got: dict = {}

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            url = urllib.parse.urlparse(self.path)
            if url.path != parsed.path:
                self.send_response(404); self.end_headers(); return
            got.update({k: v[0] for k, v in urllib.parse.parse_qs(url.query).items()})
            ok = got.get("state") == state and "code" in got and "realmId" in got
            self.send_response(200 if ok else 400)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            msg = ("Entryloc is connected to QuickBooks. You can close this tab." if ok else
                   "Entryloc couldn't connect: " + (got.get("error") or "the answer didn't match this sign-in"))
            self.wfile.write(f"<p style='font-family:sans-serif'>{msg}</p>".encode())

        def log_message(self, *a):  # keep the code out of the console
            pass

    server = HTTPServer(("127.0.0.1", parsed.port or 80), Handler)
    thread = threading.Thread(target=server.handle_request, daemon=True)
    server.timeout = timeout_s
    thread.start()
    open_browser(oauth.authorize_url(state))
    thread.join(timeout_s + 5)
    server.server_close()
    if got.get("state") != state:
        raise QuickBooksError("sign-in didn't finish", [got.get("error", "no answer from Intuit, or a different sign-in")])
    if "code" not in got or "realmId" not in got:
        raise QuickBooksError("Intuit didn't send a code", [got.get("error", "unknown")])
    oauth.finish(got["code"], got["realmId"])
    return got["realmId"]


def connect_by_paste(oauth: OAuth, read_input: Callable[[str], str] = input,
                     open_browser: Callable[[str], object] = webbrowser.open) -> str:
    """For a redirect Entryloc can't catch (Intuit's Quick Start page): open the sign-in page, then the user pastes
    the address the browser lands on (it holds ?code=&state=&realmId=). Returns the realmId."""
    state = secrets.token_urlsafe(24)
    open_browser(oauth.authorize_url(state))
    pasted = read_input("After you click Connect, copy the whole address from the browser's address bar and paste "
                        "it here (use it within a few minutes): ").strip()
    return finish_from_address(oauth, pasted, state)


def finish_from_address(oauth: OAuth, pasted: str, state: str) -> str:
    """The address the browser landed on after Connect (?code=&state=&realmId=) → tokens saved. Returns the realmId."""
    url = urllib.parse.urlparse(pasted.strip())
    if f"{url.scheme}://{url.netloc}{url.path}".rstrip("/") != oauth.keys.redirect_uri.rstrip("/"):
        raise QuickBooksError("that address isn't the app's redirect page", [f"expected {oauth.keys.redirect_uri}?code=…"])
    got = {k: v[0] for k, v in urllib.parse.parse_qs(url.query).items()}
    if got.get("error"):
        raise QuickBooksError("Intuit didn't connect", [got["error"]])
    if got.get("state") != state:
        raise QuickBooksError("that address is from a different sign-in (state doesn't match); run connect again")
    if "code" not in got or "realmId" not in got:
        raise QuickBooksError("the address has no code or company id; copy it right after clicking Connect")
    oauth.finish(got["code"], got["realmId"])
    return got["realmId"]


# ---------- the API ----------

def _error_text(body: bytes) -> str:
    try:
        data = json.loads(body)
    except ValueError:
        return body[:300].decode("utf-8", "replace")
    fault = data.get("Fault") or data.get("fault") or {}
    errs = fault.get("Error") or fault.get("error") or []
    if errs:
        return "; ".join(f"{e.get('Message') or e.get('message')}: {e.get('Detail') or e.get('detail') or ''}".strip(": ")
                         for e in errs)
    return data.get("error_description") or data.get("error") or json.dumps(data)[:300]


class QuickBooksClient:
    def __init__(self, oauth: OAuth, realm_id: str, transport: Transport | None = None):
        self.oauth, self.realm_id = oauth, realm_id
        self.transport = transport or oauth.transport
        self.base = f"{API_BASE[oauth.keys.environment]}/v3/company/{realm_id}"

    def _call(self, method: str, path: str, body: dict | None = None, params: dict | None = None) -> dict:
        q = {"minorversion": MINOR_VERSION, **(params or {})}
        url = f"{self.base}/{path}?{urllib.parse.urlencode(q)}"
        data = json.dumps(body).encode() if body is not None else None
        for attempt in (0, 1):
            headers = {"Authorization": f"Bearer {self.oauth.access_token(self.realm_id, force_refresh=attempt == 1)}",
                       "Accept": "application/json"}
            if data is not None:
                headers["Content-Type"] = "application/json"
            status, raw = self.transport(method, url, headers, data)
            if status == 401 and attempt == 0:
                continue  # the access token expired early: refresh once and retry
            if status >= 400:
                raise QuickBooksError(f"QuickBooks refused {method} {path} ({status})", [_error_text(raw)])
            return json.loads(raw)
        raise QuickBooksError("QuickBooks still refused the call after a token refresh")

    def query(self, entity: str, where: str = "", page: int = 1000) -> list[dict]:
        out, start = [], 1
        while True:
            sql = f"select * from {entity}{' where ' + where if where else ''} startposition {start} maxresults {page}"
            rows = self._call("GET", "query", params={"query": sql}).get("QueryResponse", {}).get(entity, [])
            out += rows
            if len(rows) < page:
                return out
            start += page

    def report(self, name: str, params: dict | None = None) -> dict:
        """One of QuickBooks' reports (read only), e.g. JournalReport or TrialBalance, as Intuit's JSON."""
        return self._call("GET", f"reports/{name}", params=params)

    def company_name(self) -> str:
        info = self._call("GET", f"companyinfo/{self.realm_id}")
        return info.get("CompanyInfo", {}).get("CompanyName", "")

    def accounts(self) -> list[dict]:
        return [{"id": a["Id"], "name": a["Name"], "full_name": a.get("FullyQualifiedName", a["Name"]),
                 "type": a.get("AccountType"), "sub_type": a.get("AccountSubType"), "active": a.get("Active", True)}
                for a in self.query("Account")]

    def create_account(self, name: str, account_type: str, sub_type: str | None = None) -> dict:
        """Creates an account only if no account has that name. An existing one is returned, never changed."""
        if account_type not in ACCOUNT_TYPES:
            raise QuickBooksError(f"{account_type!r} isn't a QuickBooks account type", [", ".join(ACCOUNT_TYPES)])
        for a in self.accounts():
            if a["full_name"].casefold() == name.casefold() or a["name"].casefold() == name.casefold():
                if a["type"] != account_type:
                    raise QuickBooksError(f"{name!r} already exists as {a['type']}, not {account_type}; not changed")
                return {**a, "already_there": True}
        body = {"Name": name, "AccountType": account_type, **({"AccountSubType": sub_type} if sub_type else {})}
        a = self._call("POST", "account", body)["Account"]
        return {"id": a["Id"], "name": a["Name"], "full_name": a.get("FullyQualifiedName", a["Name"]),
                "type": a["AccountType"], "sub_type": a.get("AccountSubType"), "active": True, "already_there": False}

    def vat_codes(self) -> dict[str, dict]:
        """VAT/GST codes (non-US companies): {code name: {"id", "sales": [rate], "purchase": [rate]}}, where a rate is
        {"id", "name", "percent"}. A US company returns {} (its sales tax isn't used on journal entries)."""
        country = self._call("GET", f"companyinfo/{self.realm_id}").get("CompanyInfo", {}).get("Country", "")
        if country.upper() in ("US", "USA"):
            return {}
        rates = {r["Id"]: {"id": r["Id"], "name": r.get("Name", ""), "percent": Decimal(str(r.get("RateValue", 0)))}
                 for r in self.query("TaxRate")}
        out = {}
        for t in self.query("TaxCode", "Active = true"):
            sides = {}
            for side, key in (("sales", "SalesTaxRateList"), ("purchase", "PurchaseTaxRateList")):
                details = (t.get(key) or {}).get("TaxRateDetail", [])
                sides[side] = [rates[d["TaxRateRef"]["value"]] for d in details if d["TaxRateRef"]["value"] in rates]
            out[t["Name"]] = {"id": t["Id"], **sides}
        return out

    def journal_entries_numbered(self, doc_number: str) -> list[dict]:
        safe = doc_number.replace("\\", "\\\\").replace("'", "\\'")
        return self.query("JournalEntry", f"DocNumber = '{safe}'")

    def post_journal_entry(self, payload: dict, request_id: str | None = None) -> dict:
        if payload.get("DocNumber") and self.journal_entries_numbered(payload["DocNumber"]):
            raise QuickBooksError(f"journal entry number {payload['DocNumber']} is already used in this company")
        made = self._call("POST", "journalentry", payload, params={"requestid": request_id or uuid.uuid4().hex})
        je = made["JournalEntry"]
        back = self._call("GET", f"journalentry/{je['Id']}")["JournalEntry"]
        return {"id": je["Id"], "doc_number": je.get("DocNumber"), "read_back_ok": same_lines(payload, back),
                "read_back": summarize(back)}


# ---------- Entryloc voucher → QuickBooks journal entry ----------

def _money(x: Decimal) -> Decimal:
    return x.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def journal_entry_payload(voucher: Voucher, accounts_by_name: dict[str, dict],
                          parties: dict[str, dict] | None = None, vat: dict[str, str] | None = None,
                          vat_codes: dict[str, dict] | None = None) -> dict:
    """One journal line per Entryloc entry: positive amount = Debit, negative = Credit. Checks everything first and
    raises with every problem at once. `parties` maps a ledger name to {"type": "Customer"|"Vendor", "id": ...} for
    Accounts Receivable/Payable lines.

    VAT (UK and other non-US companies): `vat` maps a ledger name to a VAT code name from `vat_codes`
    (QuickBooksClient.vat_codes()). That line's amount is the NET amount; a debit line is a purchase, a credit line a
    sale. Entryloc works out the VAT (rounded to the penny per line) and QuickBooks posts it to its VAT control account
    itself, so the voucher must balance once the VAT is counted (the bank or party line carries the gross amount).
    In the VAT summary (TxnTaxDetail) a positive amount debits VAT and a negative one credits it (checked on Intuit's
    UK sandbox, 2026-12-14); each line's own TaxAmount stays positive.
    Codes with more than one rate on a side (EC and reverse-charge codes) are refused for now."""
    parties, vat, vat_codes = parties or {}, vat or {}, vat_codes or {}
    problems = []
    ledgers = {e.ledger for e in voucher.entries}
    for name in vat:
        if name not in ledgers:
            problems.append(f"a VAT code is given for {name!r}, which isn't on this entry")
    signed_vat, tax_lines = Decimal("0"), {}
    vat_unknown = False  # a bad VAT code means the VAT can't be worked out, so the balance can't be checked
    if voucher.number and len(voucher.number) > DOC_NUMBER_MAX:
        problems.append(f"number {voucher.number!r} is longer than QuickBooks allows ({DOC_NUMBER_MAX})")
    lines = []
    for e in voucher.entries:
        acc = accounts_by_name.get(e.ledger) or next(
            (a for a in accounts_by_name.values() if a["full_name"].casefold() == e.ledger.casefold()), None)
        if acc is None:
            problems.append(f"no account {e.ledger!r} in QuickBooks")
            vat_unknown = vat_unknown or e.ledger in vat
            continue
        if not acc.get("active", True):
            problems.append(f"account {e.ledger!r} is inactive")
        if e.amount == 0:
            problems.append(f"a zero amount on {e.ledger!r}")
        detail = {"PostingType": "Debit" if e.amount > 0 else "Credit", "AccountRef": {"value": acc["id"]}}
        need = NEEDS_PARTY.get(acc.get("type"))
        if need:
            party = parties.get(e.ledger)
            if not party or party.get("type") != need:
                problems.append(f"{e.ledger!r} is {acc['type']}: QuickBooks needs a {need.lower()} on that line")
            else:
                detail["Entity"] = {"Type": need, "EntityRef": {"value": party["id"]}}
        code_name = vat.get(e.ledger)
        if code_name is not None:
            side = "purchase" if e.amount > 0 else "sales"
            code = vat_codes.get(code_name)
            if code is None:
                vat_unknown = True
                problems.append(f"no VAT code {code_name!r} in QuickBooks" + ("" if vat_codes else
                                " (this company has no VAT codes)"))
            elif len(code[side]) != 1:
                vat_unknown = True
                problems.append(f"VAT code {code_name!r} has {len(code[side])} {side} rates; Entryloc handles "
                                f"single-rate codes only for now")
            else:
                rate = code[side][0]
                net = abs(e.amount)
                tax = _money(net * rate["percent"] / 100)
                signed_vat += tax if e.amount > 0 else -tax
                detail.update({"TaxCodeRef": {"value": code["id"]}, "TaxApplicableOn": side.capitalize(),
                               "TaxAmount": float(tax)})
                t = tax_lines.setdefault(rate["id"], {"tax": Decimal("0"), "net": Decimal("0"),
                                                      "percent": rate["percent"]})
                t["tax"] += tax if e.amount > 0 else -tax  # QuickBooks: + debits VAT (purchase), - credits it (sale)
                t["net"] += net
        lines.append({"DetailType": "JournalEntryLineDetail", "Amount": float(abs(e.amount)),
                      "Description": voucher.narration[:4000], "JournalEntryLineDetail": detail})
    total = sum((e.amount for e in voucher.entries), Decimal("0"))
    if not vat_unknown and total + signed_vat != 0:
        problems.insert(0, "debits and credits don't balance" + (f" once VAT of {abs(signed_vat)} is counted"
                                                                  if vat else ""))
    if problems:
        raise QuickBooksError("this entry can't go to QuickBooks as it is", problems)
    payload = {"TxnDate": voucher.date.isoformat(), "PrivateNote": voucher.narration[:4000], "Line": lines}
    if tax_lines:
        payload["GlobalTaxCalculation"] = "TaxExcluded"
        payload["TxnTaxDetail"] = {
            "TotalTax": float(sum((t["tax"] for t in tax_lines.values()), Decimal("0"))),
            "TaxLine": [{"Amount": float(t["tax"]), "DetailType": "TaxLineDetail", "TaxLineDetail": {
                "TaxRateRef": {"value": rid}, "PercentBased": True, "TaxPercent": float(t["percent"]),
                "NetAmountTaxable": float(t["net"])}} for rid, t in tax_lines.items()]}
    if voucher.number:
        payload["DocNumber"] = voucher.number
    return payload


def summarize(je: dict) -> list[tuple[str, ...]]:
    """(posting, account id, amount, VAT code id, VAT amount) per line; the VAT fields are "" on lines without VAT."""
    out = []
    for ln in je.get("Line", []):
        if ln.get("DetailType") != "JournalEntryLineDetail":
            continue
        d = ln["JournalEntryLineDetail"]
        code = (d.get("TaxCodeRef") or {}).get("value", "")
        tax = f"{Decimal(str(d['TaxAmount'])):.2f}" if code and d.get("TaxAmount") is not None else ""
        out.append((d["PostingType"], d["AccountRef"]["value"], f"{Decimal(str(ln['Amount'])):.2f}", code, tax))
    return sorted(out)


def total_vat(je: dict) -> str:
    lines = (je.get("TxnTaxDetail") or {}).get("TaxLine", [])
    return f"{sum((Decimal(str(t.get('Amount', 0))) for t in lines), Decimal('0')):.2f}"


def same_lines(sent: dict, back: dict) -> bool:
    return (summarize(sent) == summarize(back) and sent.get("TxnDate") == back.get("TxnDate")
            and total_vat(sent) == total_vat(back))
