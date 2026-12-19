"""The workflow: import → map → CA review → checks → shadow company → CA approval → live books.

The model decides, code acts, the sandbox (the shadow Tally company) checks, the CA approves.
Every step is written to the hash-chained audit log.
"""
from __future__ import annotations

import json
from dataclasses import asdict
from pathlib import Path
from typing import Sequence

from . import __version__
from . import quickbooks as qb
from .agent import Agent, ToolExample, ToolRegistry, load_examples
from .audit import AuditLog
from .auth import Users
from .chat import ChatData, run_chat, warm_up
from .checks import Check, run_checks
from .config import EgressBlocked, Settings
from .journals.runs import JournalTesting
from .recon.runs import Reconciliation
from .ledgers import Ledger, clean_ledgers
from .llm import LLM, PROVIDERS, LLMError, make_llm
from .mapping import LedgerMapper
from .memory import Memory
from .numbering import BUILT as NUMBERING_BUILT, CHOICES as NUMBERING_CHOICES, batch_pattern, next_free, settings_differ
from .new_ledgers import NewLedgerError, allowed_groups, check_group, clean_details, clean_name, key, to_tally_xml
from .statements import StatementError, read_statement
from .store import Batch, BatchLine, Company, NewLedger, NotFound, Store, now_utc
from .tally import TallyClient, TallyError, vouchers_xml
from .tools import builtin_tools
from .vouchers import Voucher, voucher_for_line

TOOL_EXAMPLES = Path(__file__).parent / "teach" / "tool_examples.json"
LOCKED = {"approved", "posted", "post_failed"}


SOFTWARE = ("tally", "quickbooks")

# A QuickBooks account type → the TallyPrime group with the same meaning, so mapping and checks work the same way.
QB_GROUP = {
    "Bank": "Bank Accounts", "Credit Card": "Bank OCC A/c", "Accounts Receivable": "Sundry Debtors",
    "Accounts Payable": "Sundry Creditors", "Other Current Asset": "Current Assets", "Fixed Asset": "Fixed Assets",
    "Other Asset": "Current Assets", "Other Current Liability": "Current Liabilities",
    "Long Term Liability": "Loans (Liability)", "Equity": "Capital Account", "Income": "Sales Accounts",
    "Other Income": "Indirect Incomes", "Cost of Goods Sold": "Purchase Accounts", "Expense": "Indirect Expenses",
    "Other Expense": "Indirect Expenses",
}


def default_quickbooks_oauth() -> "qb.OAuth":
    """Sign-in with Intuit using the app keys on this PC (~/.entryloc/quickbooks-app.json). Sandbox only for now."""
    keys = qb.AppKeys.load()
    if keys.environment != "sandbox":
        raise qb.QuickBooksError("Entryloc works with QuickBooks sandbox companies only in this version")
    return qb.OAuth(keys, qb.TokenStore())


def default_quickbooks_client(realm_id: str) -> "qb.QuickBooksClient":
    """A QuickBooks company connected on this PC."""
    return qb.QuickBooksClient(default_quickbooks_oauth(), realm_id)


class WorkflowError(Exception):
    def __init__(self, message: str, status: int = 400, problems: Sequence[str] = ()):
        super().__init__(message)
        self.message = message
        self.status = status
        self.problems = list(problems)


def _money(value) -> str | None:
    return None if value is None else str(value)


class Service:
    def __init__(self, settings: Settings, store: Store, audit: AuditLog, llm: LLM | None,
                 tally: TallyClient | None, tool_examples: Sequence[ToolExample] = ()):
        self.settings = settings
        self.store = store
        self.audit = audit
        self.llm = llm
        self.tally = tally
        self.memory = Memory(store)
        self.users = Users(store.connect)
        self.tool_examples = list(tool_examples)
        self.quickbooks = default_quickbooks_client  # realm id → QuickBooksClient; tests swap in a fake
        self.quickbooks_oauth = default_quickbooks_oauth  # for connecting a company from the app
        self.open_browser = None  # None: the PC's default browser
        self._qb_connect: dict = {"status": "idle"}
        import threading
        self._qb_lock = threading.Lock()
        self.model_choice = self._saved_model_choice() or self._env_model_choice()
        self.journal_testing = JournalTesting(self)
        self.reconciliation = Reconciliation(self)

    @classmethod
    def from_settings(cls, settings: Settings) -> "Service":
        settings.data_dir.mkdir(parents=True, exist_ok=True)
        svc = cls(settings, Store(settings.db_path), AuditLog(settings.audit_path), None,
                  TallyClient(settings.tally_url), load_examples(TOOL_EXAMPLES))
        svc.llm = svc.make_llm()
        svc.journal_testing.mark_stale()
        svc.reconciliation.mark_stale()
        return svc

    # ---- which model the engine uses (bring your own model)
    def _env_model_choice(self) -> dict:
        s = self.settings
        return {"provider": s.model_provider, "url": s.model_url, "model": s.model, "source": "environment"}

    def _saved_model_choice(self) -> dict | None:
        """The model picked in the app, if any. A file that is broken or points off this PC is ignored."""
        path = self.settings.model_choice_path
        if not path.exists():
            return None
        try:
            saved = json.loads(path.read_text(encoding="utf-8"))
            make_llm(saved["provider"], saved["url"], saved["model"])  # validates provider and localhost
            return {"provider": saved["provider"], "url": saved["url"], "model": saved["model"], "source": "app"}
        except (OSError, ValueError, KeyError, TypeError, EgressBlocked):
            return None

    def make_llm(self, choice: dict | None = None, **kwargs) -> LLM:
        """A model client for the current choice (or the one given). kwargs: timeout, seed, num_ctx."""
        c = choice or self.model_choice
        if c["provider"] != "ollama" and self.settings.model_api_key:
            kwargs.setdefault("api_key", self.settings.model_api_key)
        if c["provider"] == "ollama":
            kwargs.setdefault("keep_alive", self.settings.model_keep_alive)
        return make_llm(c["provider"], c["url"], c["model"], **kwargs)

    def _model_choice_in(self, provider: str, url: str | None, model: str) -> dict:
        provider = (provider or "").strip()
        model = (model or "").strip()
        if provider not in PROVIDERS:
            raise WorkflowError(f"unknown model provider {provider!r}", 400, [f"use one of: {', '.join(PROVIDERS)}"])
        url = (url or "").strip() or PROVIDERS[provider]["default_url"]
        if not model:
            raise WorkflowError("name the model", 400)
        try:
            make_llm(provider, url, model)
        except EgressBlocked as e:
            raise WorkflowError("the model server must be on this PC", 400, [str(e)]) from None
        return {"provider": provider, "url": url.rstrip("/"), "model": model}

    def model_info(self) -> dict:
        llm = self.llm
        available = getattr(llm, "available", None)
        running = available() if callable(available) else None
        models: list[str] = []
        models_error = None
        lister = getattr(llm, "list_models", None)
        if running and callable(lister):
            try:
                models = lister()
            except LLMError as e:
                models_error = str(e)
        return {**self.model_choice, "running": running, "models": models, "models_error": models_error,
                "providers": [{"id": k, **v} for k, v in PROVIDERS.items()]}

    def server_models(self, provider: str, url: str | None) -> dict:
        """The models a server offers, before it is saved (for the app's model picker)."""
        choice = self._model_choice_in(provider, url, "any")
        llm = make_llm(choice["provider"], choice["url"], "any", timeout=15)
        try:
            return {"provider": choice["provider"], "url": choice["url"], "running": True, "models": llm.list_models()}
        except LLMError as e:
            return {"provider": choice["provider"], "url": choice["url"], "running": False, "models": [],
                    "error": str(e)}

    def check_model(self, provider: str | None = None, url: str | None = None, model: str | None = None) -> dict:
        """Run the compatibility check on a model (the current one if none is given). Nothing is saved."""
        from .model_check import check_model, check_summary

        choice = self._model_choice_in(provider, url, model) if provider else self.model_choice
        llm = self.make_llm(choice, timeout=600, seed=42)
        return check_summary(llm, check_model(llm))

    def set_model(self, provider: str, url: str | None, model: str, reviewer: str) -> dict:
        reviewer = " ".join((reviewer or "").split())
        if not reviewer:
            raise WorkflowError("say who is changing the model (reviewer)", 400)
        choice = self._model_choice_in(provider, url, model)
        before = {k: self.model_choice.get(k) for k in ("provider", "url", "model")}
        self.settings.data_dir.mkdir(parents=True, exist_ok=True)
        self.settings.model_choice_path.write_text(json.dumps(choice, indent=2), encoding="utf-8")
        self.model_choice = {**choice, "source": "app"}
        self.llm = self.make_llm()
        self.audit.append(f"ca:{reviewer}", "model_changed", {"from": before, "to": choice})
        return self.model_info()

    def reset_model(self, reviewer: str) -> dict:
        """Forget the app's choice and go back to the environment settings (Ministral by default)."""
        reviewer = " ".join((reviewer or "").split())
        if not reviewer:
            raise WorkflowError("say who is changing the model (reviewer)", 400)
        before = {k: self.model_choice.get(k) for k in ("provider", "url", "model")}
        self.settings.model_choice_path.unlink(missing_ok=True)
        self.model_choice = self._env_model_choice()
        self.llm = self.make_llm()
        after = {k: self.model_choice.get(k) for k in ("provider", "url", "model")}
        self.audit.append(f"ca:{reviewer}", "model_changed", {"from": before, "to": after, "reset": True})
        return self.model_info()

    # ---- helpers
    def _company(self, company_id: int) -> Company:
        try:
            return self.store.get_company(company_id)
        except NotFound:
            raise WorkflowError(f"company {company_id} not found", 404) from None

    def _batch(self, batch_id: int) -> Batch:
        try:
            return self.store.get_batch(batch_id)
        except NotFound:
            raise WorkflowError(f"batch {batch_id} not found", 404) from None

    def _checks(self, batch: Batch, lines: Sequence[BatchLine] | None = None) -> list[Check]:
        lines = self.store.get_lines(batch.id) if lines is None else lines
        pending = [nl.name for nl in self.store.list_new_ledgers(batch.company_id, ["proposed"])]
        tally = self._company(batch.company_id).software == "tally"  # TallyPrime's date rule isn't QuickBooks'
        return run_checks(lines, self._known_ledgers(batch.company_id), batch.bank_ledger,
                          batch.import_problems, self.settings.tally_educational_mode and tally, pending)

    def _known_ledgers(self, company_id: int) -> list[Ledger]:
        """The client's ledger list plus new ledgers the CA has approved (created in Tally at posting time)."""
        approved = [nl.ledger for nl in self.store.list_new_ledgers(company_id, ["approved"])]
        return self.store.get_ledgers(company_id) + approved

    def _vouchers(self, batch: Batch) -> list[Voucher]:
        by_name = {led.name: led for led in self._known_ledgers(batch.company_id)}
        vouchers = []
        for ln in self.store.get_lines(batch.id):
            if not ln.ledger or ln.ledger not in by_name:
                raise WorkflowError(f"line {ln.line_no} has no valid ledger yet", 409)
            v = voucher_for_line(ln.to_statement_line(), ln.ledger, batch.bank_ledger, by_name[ln.ledger].is_cash_or_bank)
            v.number = ln.voucher_number or ""
            vouchers.append(v)
        return vouchers

    def health(self) -> dict:
        ok, problems = self.audit.verify()
        available = getattr(self.llm, "available", None)
        running = available() if callable(available) else None
        return {
            "status": "ok",
            "version": __version__,
            "model": getattr(self.llm, "model", None),
            "model_provider": getattr(self.llm, "provider", None),
            "model_running": running,
            "ollama_running": running,  # kept for older app versions: "is the model server answering?"
            "tally_running": self.tally.is_running() if self.tally is not None else None,
            "audit_log": "ok" if ok else "broken",
            "audit_problems": problems[:5],
        }

    # ---- companies and ledger lists
    def companies(self) -> list[dict]:
        return [asdict(c) for c in self.store.list_companies()]

    def company(self, company_id: int) -> dict:
        return asdict(self._company(company_id))

    def create_company(self, name: str, tally_company: str | None = None, shadow_company: str | None = None,
                       software: str = "tally", quickbooks_realm: str | None = None, actor: str = "system") -> dict:
        name = " ".join((name or "").split())
        if not name:
            raise WorkflowError("the company name is empty")
        if software not in SOFTWARE:
            raise WorkflowError(f"software must be one of: {', '.join(SOFTWARE)}")
        if software == "quickbooks":
            realm = (quickbooks_realm or "").strip()
            if not realm.isdigit():
                raise WorkflowError("choose the QuickBooks company this client keeps its books in")
            if any(c.quickbooks_realm == realm for c in self.store.list_companies()):
                raise WorkflowError("that QuickBooks company is already set up as a client", 409)
            company = self.store.create_company(name, " ".join((tally_company or name).split()), "", "quickbooks", realm)
            self.audit.append(actor, "company_created", asdict(company))
            return asdict(company)
        tally_company = " ".join((tally_company or name).split())
        shadow_company = " ".join((shadow_company or f"{tally_company} (Shadow)").split())
        if shadow_company.lower() == tally_company.lower():
            raise WorkflowError("the shadow company must be a different Tally company from the live one")
        company = self.store.create_company(name, tally_company, shadow_company)
        self.audit.append(actor, "company_created", asdict(company))
        return asdict(company)

    def list_companies(self, software: str | None = None) -> list[dict]:
        if software is not None and software not in SOFTWARE:
            raise WorkflowError(f"software must be one of: {', '.join(SOFTWARE)}")
        return [asdict(c) for c in self.store.list_companies() if software is None or c.software == software]

    def quickbooks_connections(self) -> dict:
        """QuickBooks companies connected on this PC (`python -m ca_ai qb connect`), and which are clients already.
        Reads the local token file only: no call to Intuit, and no token values."""
        from .quickbooks import TokenStore
        try:
            connected = TokenStore().status()
        except (OSError, ValueError) as e:
            raise WorkflowError(f"couldn't read the QuickBooks connections on this PC: {e}", 503) from None
        clients = {c.quickbooks_realm: c.id for c in self.store.list_companies() if c.quickbooks_realm}
        return {"connected": [{**c, "client_id": clients.get(c["realm_id"])} for c in connected],
                "how_to_connect": "Press Connect a QuickBooks company and sign in on Intuit's page."}

    # ---- connecting a QuickBooks company from the app (Intuit's own sign-in page, in the PC's browser)
    def _qb_connected(self, oauth, realm: str, actor: str) -> None:
        name = qb.QuickBooksClient(oauth, realm).company_name()
        self.audit.append(actor, "quickbooks_connected", {"realm_id": realm, "company": name,
                                                          "environment": oauth.keys.environment})
        self._qb_connect.update(status="connected", realm_id=realm, company=name)

    def start_quickbooks_connect(self, actor: str) -> dict:
        """Opens Intuit's sign-in page in this PC's browser. With a redirect to this PC, Entryloc catches the answer
        itself (status goes from waiting to connected); otherwise the user pastes the address the browser lands on."""
        import secrets
        import threading
        import webbrowser
        with self._qb_lock:
            if self._qb_connect.get("status") == "waiting":
                raise WorkflowError("a QuickBooks sign-in is already open: finish or close it first", 409)
            try:
                oauth = self.quickbooks_oauth()
            except qb.QuickBooksError as e:
                raise WorkflowError(f"QuickBooks: {e}", 409, e.problems) from None
            browser = self.open_browser or webbrowser.open
            if not oauth.keys.catches_locally:
                state = secrets.token_urlsafe(24)
                self._qb_connect = {"status": "waiting", "mode": "paste", "state": state, "oauth": oauth}
                browser(oauth.authorize_url(state))
                return self.quickbooks_connect_status()
            self._qb_connect = {"status": "waiting", "mode": "local"}

        def run() -> None:
            try:
                realm = qb.connect_in_browser(oauth, timeout_s=300, open_browser=browser)
                self._qb_connected(oauth, realm, actor)
            except (qb.QuickBooksError, OSError) as e:
                problems = list(getattr(e, "problems", []))
                self._qb_connect.update(status="failed", error=str(e) + "".join(f" ({p})" for p in problems))
        threading.Thread(target=run, daemon=True, name="quickbooks-connect").start()
        return self.quickbooks_connect_status()

    def finish_quickbooks_connect(self, address: str, actor: str) -> dict:
        """Paste mode: the address from the browser's address bar after Connect."""
        c = self._qb_connect
        if c.get("status") != "waiting" or c.get("mode") != "paste":
            raise WorkflowError("no QuickBooks sign-in is waiting for an address; start again", 409)
        try:
            realm = qb.finish_from_address(c["oauth"], address, c["state"])
            self._qb_connected(c["oauth"], realm, actor)
        except qb.QuickBooksError as e:
            raise WorkflowError(f"QuickBooks: {e}", 400, e.problems) from None
        return self.quickbooks_connect_status()

    def quickbooks_connect_status(self) -> dict:
        return {k: v for k, v in self._qb_connect.items() if k in ("status", "mode", "realm_id", "company", "error")}

    def disconnect_quickbooks(self, realm_id: str, actor: str) -> dict:
        """Revokes Entryloc's access to a QuickBooks company and forgets its tokens. Not while a client uses it."""
        used = [c.name for c in self.store.list_companies() if c.quickbooks_realm == realm_id]
        if used:
            raise WorkflowError(f"the client {used[0]!r} keeps its books in this QuickBooks company", 409)
        oauth = self._qb_call(self.quickbooks_oauth)
        if not oauth.store.get(realm_id):
            raise WorkflowError("that QuickBooks company isn't connected on this PC", 404)
        self._qb_call(oauth.disconnect, realm_id)
        self.audit.append(actor, "quickbooks_disconnected", {"realm_id": realm_id})
        return self.quickbooks_connections()

    def set_voucher_numbering(self, company_id: int, choice: str, reviewer: str) -> dict:
        """The CA chooses how this client's vouchers are numbered (numbering.CHOICES)."""
        self._company(company_id)
        if choice not in NUMBERING_CHOICES:
            raise WorkflowError(f"unknown numbering {choice!r}; choose one of: {', '.join(NUMBERING_CHOICES)}")
        if choice not in NUMBERING_BUILT:
            raise WorkflowError(f"{NUMBERING_CHOICES[choice]}: not available yet", 501)
        self.store.set_voucher_numbering(company_id, choice)
        self.audit.append(f"ca:{reviewer}", "voucher_numbering_set", {"company_id": company_id, "choice": choice})
        return self.company(company_id)

    def _number_vouchers(self, batch: Batch, company: Company, vouchers: list[Voucher]) -> list[Voucher]:
        """Before the copy post: stop if the copy numbers vouchers differently from the real books; then give each
        voucher of a Manual-numbered type the next free number, free in both companies (2026-11-16)."""
        types = {v.vtype for v in vouchers}
        copy = self.tally.voucher_type_settings(company.shadow_company)
        real = self.tally.voucher_type_settings(company.tally_company)
        problems = settings_differ(copy, real, types)
        if problems:
            raise WorkflowError("the copy company doesn't number vouchers like the real books", 409, problems)
        numbers: dict[int, str | None] = {}
        for vt in sorted(types):
            todo = sorted((v for v in vouchers if v.vtype == vt), key=lambda v: (v.date, v.line_no or 0))
            if real[vt]["method"].lower() != "manual":
                for v in todo:  # Tally numbers these itself
                    v.number = ""
                    numbers[v.line_no] = None
                continue
            used = (self.tally.voucher_numbers(company.tally_company, vt, self.tally.books_from(company.tally_company))
                    + self.tally.voucher_numbers(company.shadow_company, vt, self.tally.books_from(company.shadow_company)))
            if company.voucher_numbering == "batch_pattern":
                given = [batch_pattern(batch.id, v.line_no) for v in todo]
                taken = {n.casefold() for n in used} & {n.casefold() for n in given}
                if taken:
                    raise WorkflowError("batch-pattern voucher numbers are already used in Tally", 409,
                                        [f"{vt} {n} is already used in the copy or the real books"
                                         for n in given if n.casefold() in taken])
            else:
                given = next_free(used, len(todo))
            for v, num in zip(todo, given):
                v.number = num
                numbers[v.line_no] = num
        self.store.set_voucher_numbers(batch.id, numbers)
        return vouchers

    def _numbers_still_free(self, company: Company, vouchers: list[Voucher]) -> None:
        """Before the live post: someone may have used one of the numbers in the real books since the copy post."""
        books_from = None
        for vt in sorted({v.vtype for v in vouchers if v.number}):
            books_from = books_from or self.tally.books_from(company.tally_company)
            used = {n.casefold() for n in self.tally.voucher_numbers(company.tally_company, vt, books_from)}
            taken = [v.number for v in vouchers if v.vtype == vt and v.number and v.number.casefold() in used]
            if taken:
                raise WorkflowError("voucher numbers are already used in the real books", 409,
                                    [f"{vt} {n} is now taken in {company.tally_company!r}; change a line and post to "
                                     "the copy again to get new numbers" for n in taken])

    def ledgers(self, company_id: int) -> list[dict]:
        self._company(company_id)
        return [asdict(led) | {"is_cash_or_bank": led.is_cash_or_bank} for led in self.store.get_ledgers(company_id)]

    def set_ledgers(self, company_id: int, ledgers: Sequence[Ledger], source: str) -> dict:
        self._company(company_id)
        cleaned = clean_ledgers(ledgers)
        if not cleaned:
            raise WorkflowError("the ledger list is empty")
        count = self.store.set_ledgers(company_id, cleaned)
        self.audit.append("system", "ledgers_set", {"company_id": company_id, "count": count, "source": source})
        return {"company_id": company_id, "count": count}

    def loaded_companies(self) -> list[dict]:
        """The TallyPrime companies that are open right now."""
        if self.tally is None:
            raise WorkflowError("Tally isn't configured", 503)
        try:
            found = self.tally.loaded_companies()
        except TallyError as e:
            raise WorkflowError(str(e), 503) from None
        return [{"name": n, "books_from": b} for n, b in sorted(found.items(), key=lambda kv: kv[0].casefold())]

    def _require_loaded(self, *names: str) -> None:
        """Entryloc sends nothing to TallyPrime for a company that isn't open there."""
        try:
            loaded = {" ".join(n.split()).casefold() for n in self.tally.loaded_companies()}
        except TallyError as e:
            raise WorkflowError(str(e), 503) from None
        for name in names:
            if " ".join(name.split()).casefold() not in loaded:
                raise WorkflowError(f"Open {name} in TallyPrime first: it isn't loaded, so Entryloc didn't send anything.", 409)

    @staticmethod
    def _tally_only(company: Company, what: str = "Posting") -> None:
        if company.software != "tally":
            raise WorkflowError(f"{what} is for TallyPrime clients; this client keeps its books in QuickBooks.", 409)

    def sync_ledgers(self, company_id: int) -> dict:
        """Read the client's ledger list from its own books: TallyPrime, or QuickBooks' chart of accounts."""
        if self._company(company_id).software == "quickbooks":
            return self.sync_ledgers_from_quickbooks(company_id)
        return self.sync_ledgers_from_tally(company_id)

    # ---- QuickBooks: accounts are the ledgers; "check with QuickBooks" stands in for the copy company
    def _qb(self, company: Company):
        if not company.quickbooks_realm:
            raise WorkflowError("this client has no QuickBooks company", 409)
        try:
            return self.quickbooks(company.quickbooks_realm)
        except qb.QuickBooksError as e:
            raise WorkflowError(f"QuickBooks: {e}", 503, e.problems) from None

    @staticmethod
    def _qb_call(fn, *args, **kwargs):
        try:
            return fn(*args, **kwargs)
        except qb.QuickBooksError as e:
            raise WorkflowError(f"QuickBooks: {e}", 503, e.problems) from None
        except OSError as e:
            raise WorkflowError(f"Can't reach QuickBooks ({e}). Check the internet connection and try again.", 503) from None

    def sync_ledgers_from_quickbooks(self, company_id: int) -> dict:
        company = self._company(company_id)
        client = self._qb(company)
        accounts = self._qb_call(client.accounts)
        ledgers = [Ledger(a["full_name"], QB_GROUP.get(a["type"] or "", "Current Assets")) for a in accounts if a["active"]]
        return self.set_ledgers(company_id, ledgers, source=f"QuickBooks company {company.quickbooks_realm}")

    def qb_number_prefix(self) -> str:
        """EL + a short code made once per install, so two Entryloc installs (or a reinstall) never number a
        QuickBooks entry the same way."""
        path = self.settings.data_dir / "install-id"
        try:
            code = path.read_text(encoding="utf-8").strip()
        except OSError:
            code = ""
        if not (len(code) == 4 and code.isalnum()):
            import secrets
            code = secrets.token_hex(2)
            path.write_text(code, encoding="utf-8")
        return f"EL{code}-"

    def _qb_vouchers(self, batch: Batch) -> list[tuple[int, Voucher]]:
        """(line number, voucher) pairs. Each entry is numbered EL<install>-<statement>-<line> in QuickBooks, so a
        line can never be posted twice (QuickBooks is asked first whether the number is already used)."""
        lines = self.store.get_lines(batch.id)
        prefix = self.qb_number_prefix()
        pairs = []
        for ln, v in zip(lines, self._vouchers(batch)):
            v.number = v.number or f"{prefix}{batch.id}-{ln.line_no}"
            pairs.append((ln.line_no, v))
        return pairs

    def _check_with_quickbooks(self, batch: Batch, company: Company, actor: str) -> dict:
        """Builds every journal entry against the client's QuickBooks accounts. Sends nothing to QuickBooks."""
        pairs = self._qb_vouchers(batch)
        client = self._qb(company)
        name = self._qb_call(client.company_name)
        accounts = {a["full_name"]: a for a in self._qb_call(client.accounts)}
        problems = []
        for line_no, v in pairs:
            try:
                qb.journal_entry_payload(v, accounts)
            except qb.QuickBooksError as e:
                problems += [f"line {line_no}: {p}" for p in (e.problems or [str(e)])]
        ok = not problems
        result = {"ok": ok, "verified": ok, "software": "quickbooks", "company": name, "created": 0,
                  "vouchers": len(pairs), "ledgers": [], "line_errors": problems, "at": now_utc()}
        self.store.update_batch(batch.id, status="shadow_posted" if ok else "proposed", shadow_result=result)
        self.audit.append(actor, "checked_with_quickbooks", {"batch_id": batch.id, **result})
        return self.batch_view(batch.id)

    def _post_to_quickbooks(self, batch: Batch, company: Company, reviewer: str) -> dict:
        """One journal entry per line, each read back from QuickBooks. If some fail, the ones that went in are
        remembered, so posting again only sends the rest."""
        if batch.status not in ("approved", "post_failed"):
            raise WorkflowError("only an approved statement can be posted to QuickBooks", 409)
        pairs = self._qb_vouchers(batch)
        client = self._qb(company)
        name = self._qb_call(client.company_name)
        accounts = {a["full_name"]: a for a in self._qb_call(client.accounts)}
        before = dict((batch.live_result or {}).get("posted") or {})
        posted, problems = dict(before), []
        for line_no, v in pairs:
            if str(line_no) in posted:
                continue
            try:
                payload = qb.journal_entry_payload(v, accounts)
                r = client.post_journal_entry(payload, request_id=f"entryloc-{batch.id}-{line_no}-{v.number}")
            except qb.QuickBooksError as e:
                problems.append(f"line {line_no}: {e}" + "".join(f"; {p}" for p in e.problems))
                continue
            except OSError as e:
                problems.append(f"line {line_no}: can't reach QuickBooks ({e}); nothing more was sent")
                break
            posted[str(line_no)] = {"id": r["id"], "doc_number": r["doc_number"], "read_back_ok": r["read_back_ok"]}
            if not r["read_back_ok"]:
                problems.append(f"line {line_no}: QuickBooks saved entry {r['doc_number']} but it reads back "
                                "differently; check it in QuickBooks")
        done = len(posted) == len(pairs) and all(p["read_back_ok"] for p in posted.values())
        result = {"ok": done, "software": "quickbooks", "company": name, "vouchers": len(pairs),
                  "created": len(posted) - len(before), "posted": posted, "ledgers": [], "line_errors": problems,
                  "at": now_utc()}
        self.store.update_batch(batch.id, status="posted" if done else "post_failed", live_result=result)
        self.audit.append(f"ca:{reviewer}", "posted_to_quickbooks", {"batch_id": batch.id, **result})
        return self.batch_view(batch.id)

    def sync_ledgers_from_tally(self, company_id: int) -> dict:
        company = self._company(company_id)
        self._tally_only(company, "Reading ledgers from Tally")
        if self.tally is None:
            raise WorkflowError("Tally isn't configured", 503)
        self._require_loaded(company.tally_company)
        try:
            ledgers = self.tally.fetch_ledgers(company.tally_company)
        except TallyError as e:
            raise WorkflowError(str(e), 503) from None
        return self.set_ledgers(company_id, ledgers, source=f"Tally company {company.tally_company!r}")

    # ---- statement batches
    def batches(self, company_id: int) -> list[dict]:
        self._company(company_id)
        return [{"id": b.id, "status": b.status, "source_file": b.source_file, "bank_ledger": b.bank_ledger,
                 "created_at": b.created_at} for b in self.store.list_batches(company_id)]

    def create_batch(self, company_id: int, filename: str, data: bytes, bank_ledger: str) -> dict:
        """Import a statement. Mapping happens next, in map_batch (the API runs it in the background)."""
        self._company(company_id)
        names = {led.name for led in self.store.get_ledgers(company_id)}
        if not names:
            raise WorkflowError("upload or sync the client's ledger list first")
        if bank_ledger not in names:
            raise WorkflowError(f"bank ledger {bank_ledger!r} isn't in the ledger list")
        try:
            result = read_statement(data, filename)
        except StatementError as e:
            raise WorkflowError(str(e)) from None
        if not result.lines:
            raise WorkflowError("no transactions found in the statement", problems=result.problems)
        batch_id = self.store.create_batch(company_id, bank_ledger, filename, result.problems, result.lines)
        self.audit.append("system", "statement_imported", {
            "batch_id": batch_id, "company_id": company_id, "file": filename, "lines": len(result.lines),
            "problems": result.problems, "newest_first": result.newest_first})
        return self.batch_view(batch_id)

    def map_batch(self, batch_id: int) -> dict:
        """Map every line that has no mapping yet (or whose model call failed). Safe to run again."""
        batch = self._batch(batch_id)
        company = self._company(batch.company_id)
        known = self._known_ledgers(company.id)
        groups = list(allowed_groups(led.group for led in known).values())
        mapper = LedgerMapper(self.llm, self.memory, company.id, company.name, known, batch.bank_ledger,
                              groups=groups)
        counts = {"rule": 0, "name": 0, "model": 0, "none": 0, "asked_ca": 0, "new_ledger": 0}
        for ln in self.store.get_lines(batch_id):
            if ln.reviewed_by or ln.source not in ("pending", "none"):
                continue
            m = mapper.map_line(ln.to_statement_line())
            if m.new_ledger:
                m.ledger = self._propose_from_model(company.id, batch_id, ln.line_no, m.new_ledger, m.reason)
                m.reason = f"new ledger proposed: {m.reason}"
                counts["new_ledger"] += 1
            self.store.set_mapping(batch_id, ln.line_no, m.ledger, m.source, m.needs_review, m.reason)
            counts[m.source] += 1
            counts["asked_ca"] += m.ledger is None
            self.audit.append("ai" if m.source == "model" else "system", "line_mapped", {
                "batch_id": batch_id, "line_no": ln.line_no, "ledger": m.ledger, "source": m.source,
                "reason": m.reason, "examples_shown": m.examples,
                "model": getattr(self.llm, "model", None) if m.source == "model" else None})
        if batch.status == "mapping":
            self.store.update_batch(batch_id, status="proposed")
        self.audit.append("system", "batch_mapped", {"batch_id": batch_id, **counts})
        return self.batch_view(batch_id)

    def _line_view(self, ln: BatchLine, by_name: dict[str, Ledger], new_by_name: dict | None = None) -> dict:
        led = by_name.get(ln.ledger or "")
        new = (new_by_name or {}).get(ln.ledger or "")
        vtype = None
        if led is not None:
            vtype = "Contra" if led.is_cash_or_bank else ("Payment" if ln.debit > 0 else "Receipt")
        return {
            "line_no": ln.line_no, "date": ln.date.isoformat(), "narration": ln.narration, "reference": ln.reference,
            "drcr": ln.drcr, "debit": _money(ln.debit), "credit": _money(ln.credit), "amount": _money(ln.amount),
            "balance": _money(ln.balance), "ledger": ln.ledger, "proposed_ledger": ln.proposed_ledger,
            "source": ln.source, "needs_review": ln.needs_review, "reason": ln.reason,
            "reviewed_by": ln.reviewed_by, "reviewed_at": ln.reviewed_at, "voucher_type": vtype,
            "voucher_number": ln.voucher_number,
            "new_ledger": None if new is None else {"id": new.id, "status": new.status, "group": new.grp},
        }

    def batch_view(self, batch_id: int) -> dict:
        batch = self._batch(batch_id)
        lines = self.store.get_lines(batch_id)
        by_name = {led.name: led for led in self._known_ledgers(batch.company_id)}
        open_new = {nl.name: nl for nl in self.store.list_new_ledgers(batch.company_id, ["proposed", "approved"])}
        used = {ln.ledger for ln in lines}
        checks = self._checks(batch, lines)
        return {
            "id": batch.id, "company_id": batch.company_id, "status": batch.status, "bank_ledger": batch.bank_ledger,
            "source_file": batch.source_file, "created_at": batch.created_at, "approved_by": batch.approved_by,
            "approved_at": batch.approved_at, "shadow_result": batch.shadow_result, "live_result": batch.live_result,
            "summary": {
                "lines": len(lines),
                "pending": sum(ln.source == "pending" for ln in lines),
                "by_rule": sum(ln.source == "rule" for ln in lines),
                "by_name": sum(ln.source == "name" for ln in lines),
                "by_model": sum(ln.source == "model" for ln in lines),
                "without_ledger": sum(ln.source != "pending" and not ln.ledger for ln in lines),
                "reviewed": sum(bool(ln.reviewed_by) for ln in lines),
                "errors": sum(c.severity == "error" for c in checks),
                "to_review": sum(c.severity == "review" for c in checks),
                "warnings": sum(c.severity == "warning" for c in checks),
                "new_ledgers_pending": sum(nl.status == "proposed" for name, nl in open_new.items() if name in used),
            },
            "lines": [self._line_view(ln, by_name, open_new) for ln in lines],
            "new_ledgers": [self._new_view(nl) for name, nl in open_new.items() if name in used],
            "checks": [asdict(c) for c in checks],
        }

    def review_line(self, batch_id: int, line_no: int, ledger: str, reviewer: str, note: str = "") -> dict:
        """A CA confirms or corrects one line. The decision is also taught to the memory."""
        batch = self._batch(batch_id)
        if batch.status in LOCKED:
            raise WorkflowError(f"batch {batch_id} is {batch.status} and can't be changed", 409)
        reviewer = " ".join((reviewer or "").split())
        if not reviewer:
            raise WorkflowError("the reviewer's name is required")
        open_new = {nl.name for nl in self.store.list_new_ledgers(batch.company_id, ["proposed", "approved"])}
        if ledger not in {led.name for led in self.store.get_ledgers(batch.company_id)} | open_new:
            raise WorkflowError(f"{ledger!r} isn't in the ledger list or among the new ledgers")
        if ledger == batch.bank_ledger:
            raise WorkflowError("a line can't be booked to its own bank account")
        try:
            line = self.store.get_line(batch_id, line_no)
        except NotFound:
            raise WorkflowError(f"line {line_no} not found in batch {batch_id}", 404) from None
        self.store.set_review(batch_id, line_no, ledger, reviewer)
        rule = self.memory.learn(batch.company_id, line.narration, line.drcr, line.amount, ledger,
                                 line.proposed_ledger, reviewer, note)
        if batch.status == "shadow_posted":  # the shadow company now holds an older version of this batch
            self.store.update_batch(batch_id, status="proposed", shadow_result=None)
        self.audit.append(f"ca:{reviewer}", "line_reviewed", {
            "batch_id": batch_id, "line_no": line_no, "proposed": line.proposed_ledger, "chosen": ledger,
            "source": line.source, "note": note, "rule": asdict(rule)})
        also = self._apply_rules(batch, line_no) if rule.status == "active" else []
        by_name = {led.name: led for led in self._known_ledgers(batch.company_id)}
        new_by_name = {nl.name: nl for nl in self.store.list_new_ledgers(batch.company_id, ["proposed", "approved"])}
        return {"line": self._line_view(self.store.get_line(batch_id, line_no), by_name, new_by_name),
                "rule": asdict(rule), "also_mapped": also}

    def _apply_rules(self, batch: Batch, decided_line: int) -> list[int]:
        """Learn within the statement (2026-11-17): after a CA decision, every line of this batch the CA hasn't
        reviewed and whose pattern now has an active rule is mapped by that rule at once, so the CA isn't asked
        again about the same kind of line (the demo statement had 12 identical 'Alfa Provisions' lines)."""
        allowed = ({led.name for led in self.store.get_ledgers(batch.company_id)} |
                   {nl.name for nl in self.store.list_new_ledgers(batch.company_id, ["proposed", "approved"])})
        changed = []
        for ln in self.store.get_lines(batch.id):
            if ln.reviewed_by or ln.line_no == decided_line:
                continue
            ledger = self.memory.rule_for(batch.company_id, ln.narration, ln.drcr)
            if ledger and ledger in allowed and ledger != batch.bank_ledger and not (
                    ln.source == "rule" and ln.ledger == ledger):
                self.store.set_mapping(batch.id, ln.line_no, ledger, "rule", False,
                                       f"same pattern as line {decided_line}, which the CA decided")
                changed.append(ln.line_no)
        if changed:
            self.audit.append("system", "lines_mapped_by_rule", {"batch_id": batch.id, "after_line": decided_line,
                                                                "lines": changed})
        return changed

    def checks(self, batch_id: int) -> list[dict]:
        return [asdict(c) for c in self._checks(self._batch(batch_id))]

    def tally_xml(self, batch_id: int, target: str = "shadow") -> str:
        batch = self._batch(batch_id)
        company = self._company(batch.company_id)
        name = company.shadow_company if target == "shadow" else company.tally_company
        return vouchers_xml(name, self._vouchers(batch))

    def post_shadow(self, batch_id: int, actor: str = "system") -> dict:
        """Post to the shadow company (a copy of the books), so Tally itself checks every voucher first."""
        batch = self._batch(batch_id)
        if batch.status in LOCKED:
            raise WorkflowError(f"batch {batch_id} is {batch.status}", 409)
        errors = [c for c in self._checks(batch) if c.severity == "error"]
        if errors:
            raise WorkflowError("fix these before posting to the shadow company", 409,
                                [f"line {c.line_no}: {c.message}" if c.line_no else c.message for c in errors])
        company = self._company(batch.company_id)
        if company.software == "quickbooks":
            return self._check_with_quickbooks(batch, company, actor)
        self._tally_only(company)
        vouchers = self._vouchers(batch)
        if self.tally is None:
            raise WorkflowError("Tally isn't configured", 503)
        self._require_loaded(company.shadow_company, company.tally_company)  # numbering reads both
        try:
            if company.voucher_numbering in ("next_free", "batch_pattern"):
                vouchers = self._number_vouchers(batch, company, vouchers)
            ledgers = self._create_in_tally(batch, company.shadow_company, "shadow_result", actor)
            if not all(r["ok"] for r in ledgers):
                result = {"ok": False, "verified": False, "company": company.shadow_company, "created": 0,
                          "vouchers": len(vouchers), "ledgers": ledgers, "at": now_utc(),
                          "line_errors": [r["problem"] for r in ledgers if not r["ok"]]}
                self.store.update_batch(batch_id, status="proposed", shadow_result=result)
                self.audit.append(actor, "posted_to_shadow", {"batch_id": batch_id, **result})
                return self.batch_view(batch_id)
            outcome = self.tally.import_vouchers(company.shadow_company, vouchers)
        except TallyError as e:
            raise WorkflowError(str(e), 503) from None
        verified = outcome.ok and outcome.created == len(vouchers)
        result = {**outcome.as_dict(), "company": company.shadow_company, "vouchers": len(vouchers),
                  "verified": verified, "ledgers": ledgers, "at": now_utc()}
        self.store.update_batch(batch_id, status="shadow_posted" if verified else "proposed", shadow_result=result)
        self.audit.append(actor, "posted_to_shadow", {"batch_id": batch_id, **result})
        return self.batch_view(batch_id)

    def approve(self, batch_id: int, reviewer: str) -> dict:
        batch = self._batch(batch_id)
        reviewer = " ".join((reviewer or "").split())
        if not reviewer:
            raise WorkflowError("the approver's name is required")
        if batch.status != "shadow_posted":
            if self._company(batch.company_id).software == "quickbooks":
                raise WorkflowError("check the statement with QuickBooks first, and fix any problem it finds", 409)
            raise WorkflowError("post the batch to the shadow company first, and make sure Tally accepted every voucher", 409)
        blocking = [c for c in self._checks(batch) if c.severity in ("error", "review")]
        if blocking:
            raise WorkflowError("these must be fixed or reviewed before approval", 409,
                                [f"line {c.line_no}: {c.message}" if c.line_no else c.message for c in blocking])
        self.store.update_batch(batch_id, status="approved", approved_by=reviewer, approved_at=now_utc())
        self.audit.append(f"ca:{reviewer}", "batch_approved", {"batch_id": batch_id})
        return self.batch_view(batch_id)

    def post_live(self, batch_id: int, reviewer: str, confirm: bool) -> dict:
        """Post an approved batch to the live company. Needs an explicit confirm, and never runs twice."""
        if not confirm:
            raise WorkflowError("posting to the live books needs confirm=true")
        batch = self._batch(batch_id)
        company = self._company(batch.company_id)
        if company.software == "quickbooks":
            return self._post_to_quickbooks(batch, company, reviewer)
        if batch.status != "approved":
            raise WorkflowError("only an approved batch can be posted to the live books", 409)
        self._tally_only(company)
        vouchers = self._vouchers(batch)
        if self.tally is None:
            raise WorkflowError("Tally isn't configured", 503)
        self._require_loaded(company.tally_company)
        try:
            self._numbers_still_free(company, vouchers)
            ledgers = self._create_in_tally(batch, company.tally_company, "live_result", f"ca:{reviewer}")
            if not all(r["ok"] for r in ledgers):
                # No voucher was sent, so the batch stays approved: fix the ledger in Tally and post again.
                result = {"ok": False, "company": company.tally_company, "created": 0, "vouchers": len(vouchers),
                          "ledgers": ledgers, "at": now_utc(),
                          "line_errors": [r["problem"] for r in ledgers if not r["ok"]]}
                self.store.update_batch(batch_id, live_result=result)
                self.audit.append(f"ca:{reviewer}", "posted_to_live", {"batch_id": batch_id, **result})
                return self.batch_view(batch_id)
            outcome = self.tally.import_vouchers(company.tally_company, vouchers)
        except TallyError as e:
            raise WorkflowError(str(e), 503) from None
        done = outcome.ok and outcome.created == len(vouchers)
        result = {**outcome.as_dict(), "company": company.tally_company, "vouchers": len(vouchers),
                  "ledgers": ledgers, "at": now_utc()}
        # post_failed is locked: re-posting could duplicate the vouchers Tally did accept; check Tally first.
        self.store.update_batch(batch_id, status="posted" if done else "post_failed", live_result=result)
        self.audit.append(f"ca:{reviewer}", "posted_to_live", {"batch_id": batch_id, **result})
        return self.batch_view(batch_id)

    # ---- new ledgers: proposed → approved by the CA → created in the shadow, then the live company
    def _new_view(self, nl: NewLedger) -> dict:
        return {"id": nl.id, "company_id": nl.company_id, "name": nl.name, "group": nl.grp, "details": nl.details,
                "status": nl.status, "source": nl.source, "proposed_by": nl.proposed_by, "reason": nl.reason,
                "batch_id": nl.batch_id, "line_no": nl.line_no, "approved_by": nl.approved_by,
                "approved_at": nl.approved_at, "shadow_result": nl.shadow_result, "live_result": nl.live_result,
                "created_at": nl.created_at}

    def _new_ledger(self, new_id: int) -> NewLedger:
        try:
            return self.store.get_new_ledger(new_id)
        except NotFound:
            raise WorkflowError(f"new ledger {new_id} not found", 404) from None

    def _validate_new(self, company_id: int, name: str, group: str, details: dict | None,
                      exclude_id: int | None = None) -> tuple[str, str, dict]:
        """A new ledger must have a name no ledger or open proposal uses, one of Tally's groups, and valid details."""
        name = clean_name(name)
        if not name:
            raise WorkflowError("the new ledger's name is empty")
        ledgers = self.store.get_ledgers(company_id)
        if key(name) in {key(led.name) for led in ledgers}:
            raise WorkflowError(f"{name!r} is already in the ledger list; book the line to it instead")
        for nl in self.store.list_new_ledgers(company_id, ["proposed", "approved"]):
            if nl.id != exclude_id and key(nl.name) == key(name):
                raise WorkflowError(f"{name!r} is already a new ledger ({nl.status}, id {nl.id})")
        try:
            return name, check_group(group, (led.group for led in ledgers)), clean_details(details)
        except NewLedgerError as e:
            raise WorkflowError(str(e)) from None

    def _propose_from_model(self, company_id: int, batch_id: int, line_no: int, proposal: dict, reason: str) -> str:
        """The model named a party that isn't in the list: reuse an open proposal for it, or open a new one."""
        for nl in self.store.list_new_ledgers(company_id, ["proposed", "approved"]):
            if key(nl.name) == key(proposal["name"]):
                return nl.name
        name, group, details = self._validate_new(company_id, proposal["name"], proposal["group"], {})
        new_id = self.store.create_new_ledger(company_id, name, group, details, "proposed", "model",
                                              getattr(self.llm, "model", None) or "model", reason, batch_id, line_no)
        self.audit.append("ai", "new_ledger_proposed", {"id": new_id, "company_id": company_id, "name": name,
                                                        "group": group, "batch_id": batch_id, "line_no": line_no,
                                                        "reason": reason, "model": getattr(self.llm, "model", None)})
        return name

    def new_ledgers(self, company_id: int, status: str | None = None) -> list[dict]:
        self._company(company_id)
        return [self._new_view(nl) for nl in self.store.list_new_ledgers(company_id, [status] if status else None)]

    def new_ledger(self, new_id: int) -> dict:
        return self._new_view(self._new_ledger(new_id))

    def propose_new_ledger(self, company_id: int, name: str, group: str, details: dict | None, proposed_by: str,
                           reason: str = "") -> dict:
        """Someone in the office proposes a ledger; a CA approves it before it is created anywhere."""
        self._company(company_id)
        proposed_by = clean_name(proposed_by)
        if not proposed_by:
            raise WorkflowError("who is proposing the ledger is required")
        name, group, details = self._validate_new(company_id, name, group, details)
        new_id = self.store.create_new_ledger(company_id, name, group, details, "proposed", "ca", proposed_by, reason)
        self.audit.append(proposed_by, "new_ledger_proposed", {"id": new_id, "company_id": company_id,
                                                              "name": name, "group": group, "details": details})
        return self.new_ledger(new_id)

    def approve_new_ledger(self, new_id: int, reviewer: str, name: str | None = None, group: str | None = None,
                           details: dict | None = None) -> dict:
        """The CA approves a proposal, optionally correcting its name, group or details first."""
        nl = self._new_ledger(new_id)
        reviewer = clean_name(reviewer)
        if not reviewer:
            raise WorkflowError("the approver's name is required")
        if nl.status != "proposed":
            raise WorkflowError(f"new ledger {new_id} is {nl.status}, not waiting for approval", 409)
        new_name, new_group, new_details = self._validate_new(
            nl.company_id, nl.name if name is None else name, nl.grp if group is None else group,
            nl.details if details is None else details, exclude_id=nl.id)
        if new_name != nl.name:
            self.store.rename_line_ledger(nl.company_id, nl.name, new_name)
        self.store.update_new_ledger(new_id, name=new_name, grp=new_group, details=new_details, status="approved",
                                     approved_by=reviewer, approved_at=now_utc())
        self.audit.append(f"ca:{reviewer}", "new_ledger_approved", {
            "id": new_id, "proposed": {"name": nl.name, "group": nl.grp, "details": nl.details},
            "approved": {"name": new_name, "group": new_group, "details": new_details}})
        return self.new_ledger(new_id)

    def reject_new_ledger(self, new_id: int, reviewer: str, reason: str = "") -> dict:
        """The CA rejects a proposal: lines booked to it lose their ledger and need a decision again."""
        nl = self._new_ledger(new_id)
        reviewer = clean_name(reviewer)
        if not reviewer:
            raise WorkflowError("the reviewer's name is required")
        if nl.status not in ("proposed", "approved"):
            raise WorkflowError(f"new ledger {new_id} is {nl.status} and can't be rejected", 409)
        if nl.shadow_result or nl.live_result:
            raise WorkflowError(f"{nl.name!r} has already been sent to Tally; fix it there instead", 409)
        cleared = self.store.rename_line_ledger(nl.company_id, nl.name, None)
        self.store.update_new_ledger(new_id, status="rejected", reason=clean_name(reason) or nl.reason)
        self.audit.append(f"ca:{reviewer}", "new_ledger_rejected", {"id": new_id, "name": nl.name,
                                                                       "lines_cleared": cleared, "reason": reason})
        return self.new_ledger(new_id)

    def line_new_ledger(self, batch_id: int, line_no: int, name: str, group: str, details: dict | None,
                        reviewer: str, note: str = "") -> dict:
        """The CA creates a ledger while reviewing a line: approved at once, and the line is booked to it."""
        batch = self._batch(batch_id)
        if batch.status in LOCKED:
            raise WorkflowError(f"batch {batch_id} is {batch.status} and can't be changed", 409)
        reviewer = clean_name(reviewer)
        if not reviewer:
            raise WorkflowError("the reviewer's name is required")
        try:
            self.store.get_line(batch_id, line_no)
        except NotFound:
            raise WorkflowError(f"line {line_no} not found in batch {batch_id}", 404) from None
        name, group, details = self._validate_new(batch.company_id, name, group, details)
        new_id = self.store.create_new_ledger(batch.company_id, name, group, details, "approved", "ca", reviewer,
                                              note, batch_id, line_no, approved_by=reviewer)
        self.audit.append(f"ca:{reviewer}", "new_ledger_approved", {"id": new_id, "name": name, "group": group,
                                                                       "details": details, "batch_id": batch_id,
                                                                       "line_no": line_no})
        return {**self.review_line(batch_id, line_no, name, reviewer, note), "new_ledger": self.new_ledger(new_id)}

    def _create_in_tally(self, batch: Batch, tally_company: str, field: str, actor: str) -> list[dict]:
        """Create the batch's approved new ledgers in one Tally company, before its vouchers. A ledger that is
        already there under the same group is fine; under another group it is never overwritten (guards, 2026-11-14)."""
        names = {ln.ledger for ln in self.store.get_lines(batch.id)}
        todo = [nl for nl in self.store.list_new_ledgers(batch.company_id, ["approved"]) if nl.name in names]
        if not todo:
            return []
        in_tally = {key(led.name): led for led in self.tally.fetch_ledgers(tally_company)}
        books_from = None
        results = []
        for nl in todo:
            have = in_tally.get(key(nl.name))
            if have is not None:
                ok = key(have.group) == key(nl.grp)
                result = {"name": nl.name, "ok": ok, "created": 0, "already_there": True,
                          "problem": "" if ok else f"ledger {nl.name!r} already exists in {tally_company!r} under "
                                                    f"{have.group!r}, not {nl.grp!r}; it was left as it is"}
            else:
                books_from = books_from or self.tally.books_from(tally_company)
                outcome = self.tally.import_masters(tally_company, to_tally_xml(nl.name, nl.grp, nl.details, books_from))
                ok = outcome.ok and outcome.created == 1
                problem = "; ".join(outcome.line_errors) or ("" if ok else "Tally didn't create it and gave no reason")
                result = {"name": nl.name, "ok": ok, "created": outcome.created, "already_there": False,
                          "problem": f"ledger {nl.name!r}: {problem}" if problem else ""}
            result.update(company=tally_company, at=now_utc())
            self.store.update_new_ledger(nl.id, **{field: result})
            if ok and field == "live_result":
                self.store.update_new_ledger(nl.id, status="created")
                self.store.add_ledger(batch.company_id, nl.ledger)
            self.audit.append(actor, "ledger_created" if ok else "ledger_not_created",
                              {"new_ledger_id": nl.id, "batch_id": batch.id, **result})
            results.append(result)
        return results

    # ---- teaching
    def rules(self, company_id: int) -> list[dict]:
        self._company(company_id)
        return self.memory.rules(company_id)

    def forget_rule(self, company_id: int, key: str, drcr: str, reviewer: str) -> dict:
        self._company(company_id)
        removed = self.memory.forget_rule(company_id, key, drcr)
        if not removed:
            raise WorkflowError("no such rule", 404)
        self.audit.append(f"ca:{reviewer}", "rule_forgotten", {"company_id": company_id, "key": key, "drcr": drcr})
        return {"removed": True}

    def export_finetune(self, company_id: int, bank_ledger: str) -> str:
        company = self._company(company_id)
        return self.memory.export_finetune(company_id, company.name, self.store.get_ledgers(company_id), bank_ledger)

    # ---- the tool-using agent
    def ask(self, company_id: int, question: str) -> dict:
        company = self._company(company_id)
        if self.llm is None:
            raise WorkflowError("no model is configured", 503)
        registry = ToolRegistry(builtin_tools(self.store.get_ledgers(company_id)))
        agent = Agent(self.llm, registry, self.audit, self.tool_examples)
        try:
            result = agent.run(question, context=f"Client: {company.name}")
        except LLMError as e:
            raise WorkflowError(str(e), 503) from None
        return {"answer": result.answer, "finished": result.finished, "proposals": result.proposals,
                "steps": [{"tool": s.tool, "args": s.args, "result": s.result} for s in result.steps]}

    # ---- Ask Entryloc: the read-only chat (chat.py)
    def chat(self, company_id: int, question: str, history: Sequence[dict] | None = None) -> dict:
        company = self._company(company_id)
        if not question.strip():
            raise WorkflowError("type a question")
        if self.llm is None:
            raise WorkflowError("no model is configured", 503)
        data = ChatData(self.store, self.audit, self.memory, company, self.model_info)
        try:
            return run_chat(self.llm, data, question.strip(), history, self.audit)
        except LLMError as e:
            raise WorkflowError(f"The AI model didn't answer: {e}", 503) from None

    def chat_warm_up(self, company_id: int) -> bool:
        """Have the model read the chat's fixed prompt now, so the first question doesn't wait for it."""
        if self.llm is None:
            return False
        company = self._company(company_id)
        return warm_up(self.llm, ChatData(self.store, self.audit, self.memory, company, self.model_info))
