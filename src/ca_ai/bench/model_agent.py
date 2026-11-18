"""Agent v2 for test v2: a local model (Ministral 3 8B by default) imports a sample file into TallyPrime by
calling typed Tally tools, the way agent v1's code did and the way Claude worked Tally in the 2026-11-07 session.

The model reads the sheet and decides every record: which ledgers and vouchers to create, with which groups,
fields, sides, voucher types and numbers, and which ledgers a voucher needs first. Code only runs the tools:
it builds the Tally XML in the formats the 2026-11-07 probes found (the same builders as agent v1), posts it
to the test company, and hands Tally's answer back to the model so it can correct itself.

The tools refuse, without posting, what TallyPrime would refuse: unbalanced vouchers, ledgers that don't exist,
and dates educational mode doesn't take (a voucher Tally refuses leaves a trace that locks its ledgers).

ReplayLLM is a stand-in for the model that replays agent v1's reading of the sheet as tool calls. If the replay
scores what v1 scores, the tool layer is right, and any gap in a model run is the model's.
"""
from __future__ import annotations

import difflib
import json
import re
import time
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from ..agent import Agent, Tool, ToolRegistry
from ..guards import ledger_conflict, remember_voucher, voucher_clash
from ..llm import ChatReply, LLMError
from ..sheet_import import (CASH_BANK_GROUPS, LEDGER_ROLES, VOUCHER_ROLES, ImportReport, LedgerRec, RuleJudge,
                            SheetImportAgent, VoucherRec, as_date, as_text, educational_ok, find_roles, ledger_xml,
                            money, norm, parse_ledgers, parse_sales_columns, parse_voucher_rows, read_sheet,
                            voucher_xml)

VOUCHER_TYPES = ("Receipt", "Payment", "Contra", "Journal", "Sales", "Purchase", "Credit Note", "Debit Note")

SYSTEM = """You import one spreadsheet into TallyPrime for an Indian chartered accountant's office, using the tools.

The sheet is one of Tally's own Excel import templates. It holds either ledger masters, or vouchers (one row per ledger entry, or one row per invoice with the tax in separate columns).

Copy, never change:
- Copy names, numbers, dates, GSTINs, PANs, account numbers and other text exactly as the sheet writes them, including spelling mistakes. A CA's books must match the source.
- Never change a date or a voucher number. Give every voucher the date the sheet gives it. The tool knows which dates this TallyPrime accepts: call create_voucher for EVERY voucher in the sheet and let the tool answer. If it says a voucher is left out, accept that and go on.

Reading the rows:
- A row whose name (for ledgers) or date (for vouchers) is empty continues the record above it: another address line, another opening bill, or another entry of the same voucher. Put those values into the record above.
- An Alias column holds another name for the same ledger: pass it in that ledger's aliases. Never create a separate ledger for an alias.
- Amounts go in as plain positive numbers with a side, Dr or Cr. Where one amount column holds signed numbers, a negative amount is Cr. In an invoice row, the party is debited with the invoice total and the sales ledger and each tax column are credited.
- A voucher's Dr total must equal its Cr total.

Order of work:
- For vouchers: first call list_ledgers, then create_ledger for every ledger the vouchers use that isn't there yet, under the Tally group it belongs to (create_ledger lists the groups it accepts). Then create the vouchers.
- Make one tool call per record.
- For ledger masters: send EVERY ledger in the sheet to create_ledger, even one that list_ledgers shows already exists. The tool then adds the sheet's details to it, or tells you why it can't.

When a tool says no:
- "error": fix the call and try again. Don't move on and don't say you are done while a record has an unfixed error.
- "needs_ca" or "left_out": leave that record and go on; the CA will see it.
- When every record in the sheet has been sent to a tool, reply with one short line saying what you created and what was left out, and call no tool."""

FOLLOW_UP = ("Some records in this sheet were not created because a tool call failed and wasn't fixed. Fix and retry "
             "each one below, copying the values exactly from the sheet. If one truly can't be done, say why in your "
             "final line.")

TASK = "Import every record in this sheet into TallyPrime."


class _Args(BaseModel):
    # Unknown argument names are refused, naming the field: run 9 sent "transaction_type" for
    # "bank_transaction_type", and the tool silently dropped it (2026-11-17).
    model_config = ConfigDict(coerce_numbers_to_str=True, extra="forbid")


class BillArgs(_Args):
    date: str = Field(description="Bill date, YYYY-MM-DD")
    name: str = Field(description="Bill name or number")
    amount: str = Field(description="Plain positive number")
    side: Literal["Dr", "Cr"]


class LedgerArgs(_Args):
    name: str
    group: str = Field(description="Tally group it goes under, e.g. Sundry Debtors, Sundry Creditors, Bank Accounts, "
                                   "Cash-in-Hand, Sales Accounts, Purchase Accounts, Duties & Taxes, Indirect Expenses")
    opening_balance: str = Field("", description="Plain positive number; leave empty if none")
    opening_side: Literal["Dr", "Cr", ""] = ""
    aliases: list[str] = []
    address_lines: list[str] = []
    state: str = ""
    country: str = ""
    pincode: str = ""
    pan: str = ""
    gstin: str = ""
    gst_registration_type: str = Field("", description="e.g. Regular, Composition, Unregistered")
    bank_account_holder: str = ""
    bank_account_number: str = ""
    ifsc: str = ""
    bank_name: str = ""
    branch: str = ""
    bank_ref_id: str = Field("", description="Ref ID / transaction name of a party's bank details")
    bank_transaction_type: str = Field("", description="Default transaction type of a party's bank details, "
                                                       "e.g. Inter Bank Transfer, NEFT, Cheque")
    opening_bills: list[BillArgs] = []


class EntryArgs(_Args):
    ledger: str
    amount: str = Field(description="Plain positive number")
    side: Literal["Dr", "Cr"]
    bank_transaction_type: str = Field("", description="Only on a bank ledger's entry that has bank details, "
                                                       "e.g. Cheque, NEFT, Inter Bank Transfer")
    instrument_number: str = ""
    instrument_date: str = Field("", description="YYYY-MM-DD")
    favouring: str = ""
    cross_using: str = ""
    account_number: str = ""
    bank_name: str = ""
    ifsc: str = ""
    remarks: str = ""


class VoucherArgs(_Args):
    date: str = Field(description="YYYY-MM-DD")
    voucher_type: Literal["Receipt", "Payment", "Contra", "Journal", "Sales", "Purchase", "Credit Note", "Debit Note"]
    number: str = Field("", description="Voucher number as written in the sheet")
    entries: list[EntryArgs]


class NoArgs(_Args):
    pass


def sheet_text(path: Path) -> tuple[str, int]:
    """The sheet as the model sees it: one line per row, 'Column = value' for every filled cell."""
    header, rows = read_sheet(path)
    lines = [f"File: {path.name}", f"Columns: {' | '.join(h for h in header if h)}"]
    for n, row in enumerate(rows, start=1):
        cells = [f"{(header[i] if i < len(header) and header[i] else f'Column {i + 1}')} = {as_text(v)}"
                 for i, v in enumerate(row) if v not in (None, "") and as_text(v)]
        lines.append(f"Row {n}: " + "; ".join(cells))
    return "\n".join(lines), len(rows)


STANDARD_GROUPS = ("Bank Accounts, Bank OD A/c, Branch / Divisions, Capital Account, Cash-in-Hand, Current Assets, "
                   "Current Liabilities, Deposits (Asset), Direct Expenses, Direct Incomes, Duties & Taxes, Fixed Assets, "
                   "Indirect Expenses, Indirect Incomes, Investments, Loans & Advances (Asset), Loans (Liability), "
                   "Misc. Expenses (ASSET), Provisions, Purchase Accounts, Reserves & Surplus, Sales Accounts, "
                   "Secured Loans, Stock-in-Hand, Sundry Creditors, Sundry Debtors, Suspense A/c, Unsecured Loans")


@dataclass
class SheetFacts:
    """What the sheet really contains, so the tools can refuse values the model made up (runs 5-7: moved dates,
    a 'corrected' ledger name, Hindi aliases created as ledgers)."""
    dates: set = field(default_factory=set)
    texts: dict = field(default_factory=dict)  # casefolded cell text -> set of column headers it appears under
    headers: list = field(default_factory=list)
    originals: dict = field(default_factory=dict)  # casefolded -> as written

    @classmethod
    def read(cls, path: Path) -> "SheetFacts":
        header, rows = read_sheet(path)
        facts = cls(headers=[as_text(h) for h in header])
        for row in rows:
            for i, value in enumerate(row):
                if value in (None, ""):
                    continue
                d = as_date(value)
                if d is not None:
                    facts.dates.add(d)
                text = as_text(value)
                if text:
                    head = facts.headers[i] if i < len(facts.headers) else ""
                    facts.texts.setdefault(norm(text), set()).add(head)
                    facts.originals.setdefault(norm(text), text)
        return facts

    def name_problem(self, name: str) -> str | None:
        """None if the sheet has this name as a value or as (a word group in) a column header."""
        key = norm(name)
        heads = self.texts.get(key)
        if heads:
            if all("alias" in norm(h) for h in heads):
                return (f"{name!r} is in the Alias column of the sheet. Pass it in the aliases of its ledger; don't "
                        f"create it as a ledger")
            return None
        if any(re.search(rf"(^|\W){re.escape(key)}($|\W)", norm(h)) for h in self.headers if h):
            return None
        close = difflib.get_close_matches(key, list(self.texts), n=1, cutoff=0.8)
        hint = (f" The sheet has {self.originals.get(close[0], close[0])!r}: copy names exactly, spelling included."
                if close else "")
        return f"the sheet has no name {name!r}.{hint}"


@dataclass
class ModelImportReport(ImportReport):
    model: str = ""
    answer: str = ""
    finished: bool = False
    tool_calls: list[dict] = field(default_factory=list)
    model_calls: list[dict] = field(default_factory=list)

    def summary(self) -> str:
        base = super().summary()
        secs = sum(c.get("seconds", 0) for c in self.model_calls)
        retries = sum(1 for c in self.model_calls if "retry_after_error" in c)
        replies = len(self.model_calls) - retries
        tail = f"; {len(self.tool_calls)} tool calls, {replies} model replies, {secs:.0f}s model time"
        if retries:
            tail += f", {retries} retries after a dropped connection"
        return base + tail + ("" if self.finished else "; the model didn't finish")


class RecordingLLM:
    """Wraps the model client and keeps each reply's timing and token counts."""

    def __init__(self, inner):
        self.inner = inner
        self.model = inner.model
        self.calls: list[dict] = []

    RETRY_WAITS = (15, 30, 60, 60, 60, 60)  # about 5 minutes: long enough for the tunnel to reconnect

    def chat(self, messages, **kwargs) -> ChatReply:
        t0 = time.perf_counter()
        for wait in (*self.RETRY_WAITS, None):
            try:
                reply = self.inner.chat(messages, **kwargs)
                break
            except LLMError as e:  # the tunnel to the Codespace dropped: wait for it to come back, then ask again
                if wait is None:
                    raise
                self.calls.append({"retry_after_error": str(e)[:200], "waited_seconds": wait})
                time.sleep(wait)
        stats = {k: v for k, v in (reply.stats or {}).items() if v is not None}
        self.calls.append({"seconds": round(time.perf_counter() - t0, 1),
                           "prompt_tokens": stats.get("prompt_eval_count"), "output_tokens": stats.get("eval_count"),
                           "tool_calls": len(reply.tool_calls), "text": reply.content[:400]})
        return reply


class TallyTools:
    """The typed tools the model may call. Each runs on the test company only (the lab names it in every request)."""

    def __init__(self, lab, report: ModelImportReport, educational_mode: bool = True, sheet: "SheetFacts | None" = None):
        self.lab = lab
        self.sheet = sheet
        self._groups: dict[str, str] | None = None
        self.report = report
        self.educational_mode = educational_mode
        self.posted: set[tuple] = set()

    # -- helpers
    def _post(self, kind: str, label: str, xml: str) -> tuple[bool, list[str]]:
        outcome, _ = self.lab.import_xml("All Masters" if kind == "ledger" else "Vouchers", xml)
        ok = outcome.ok and (outcome.created + outcome.altered) > 0
        self.report.requests.append({"kind": kind, "label": label, "xml": xml, "ok": ok,
                                     "line_errors": outcome.line_errors, "created": outcome.created})
        return ok, outcome.line_errors

    def _ledgers(self) -> dict[str, str]:
        return self.lab.ledger_groups()

    def groups(self) -> list[str]:
        if self._groups is None:
            names = self.lab.group_names() if hasattr(self.lab, "group_names") else []
            names = names or [g.strip() for g in STANDARD_GROUPS.split(",")]
            self._groups = {norm(n): n for n in names}
        return sorted(self._groups.values())

    def _group(self, wanted: str) -> str | None:
        self.groups()
        return self._groups.get(norm(wanted))

    # -- tools
    def list_ledgers(self, _: NoArgs) -> dict:
        groups = self._ledgers()
        return {"ledgers": [{"name": n, "group": groups.get(norm(n), "")} for n in self.lab.ledger_names()]}

    def create_ledger(self, a: LedgerArgs) -> dict:
        name = as_text(a.name)
        if not name or not as_text(a.group):
            return {"ok": False, "error": "name and group are both needed"}
        group = self._group(a.group)
        if group is None:  # run 5 used 'Finance Costs', which Tally doesn't have
            return {"ok": False, "error": f"Tally has no group {a.group!r}. Use one of: {', '.join(self.groups())}"}
        if self.sheet is not None:
            problem = self.sheet.name_problem(name)
            if problem:
                return {"ok": False, "error": problem}
        aliases = [as_text(x) for x in a.aliases if as_text(x)]
        taken = self._ledgers()
        clashing = [x for x in aliases if norm(x) in taken and norm(x) != norm(name)]
        if clashing:  # run 9: Tally silently refused 'Tax - CGST @ 9 %' because its alias 'CGST' is a ledger's name
            aliases = [x for x in aliases if x not in clashing]
            self.report.flags.append(f"ledger {name}: alias {', '.join(clashing)} left out; it is the name of "
                                     "another ledger in the company")
        led = LedgerRec(name=name, group=group, aliases=aliases,
                        addresses=[as_text(x) for x in a.address_lines if as_text(x)])
        if as_text(a.opening_balance):
            amount = money(a.opening_balance)
            if amount is None:
                return {"ok": False, "error": f"opening_balance {a.opening_balance!r} isn't a number"}
            if not a.opening_side:
                return {"ok": False, "error": "give opening_side, Dr or Cr, with the opening balance"}
            led.opening = (abs(amount), a.opening_side)
        for bill in a.opening_bills:
            when, amount = as_date(bill.date), money(bill.amount)
            if when is None or amount is None:
                return {"ok": False, "error": f"bill {bill.name!r}: date must be YYYY-MM-DD and amount a number"}
            led.bills.append({"date": when, "name": as_text(bill.name), "amount": abs(amount), "drcr": bill.side})
        fields = {"state": a.state, "country": a.country, "pincode": a.pincode, "pan": a.pan, "gstin": a.gstin,
                  "gst_registration_type": a.gst_registration_type, "bank_holder": a.bank_account_holder,
                  "bank_account": a.bank_account_number, "bank_ifsc": a.ifsc, "bank_name": a.bank_name,
                  "bank_branch": a.branch, "bank_ref": a.bank_ref_id, "bank_txn_type": a.bank_transaction_type}
        led.fields = {k: as_text(v) for k, v in fields.items() if as_text(v)}
        have = self.lab.ledger_brief().get(norm(name))
        if have and norm(name) not in getattr(self.lab, "harness_leftovers", set()):
            why = ledger_conflict(have, led.group, led.opening)
            if why:
                self.report.flags.append(f"ledger {name}: {why}; left as it is in Tally")
                return {"ok": False, "needs_ca": True,
                        "message": f"Not changed: a ledger named {name} already exists and {why}. Leave it as it "
                                   "is and go on; the CA will decide."}
        with_bills, note = bool(led.bills), ""
        if with_bills and self.educational_mode and any(not educational_ok(b["date"]) for b in led.bills):
            with_bills = False
            self.report.skipped_educational.append(f"opening bills of {name} ({len(led.bills)})")
            note = "opening bills left out: educational mode refuses their dates"
        xml = ledger_xml(led, self.lab.books_from, with_bills)
        ok, errors = self._post("ledger", name, xml)
        if not ok and any("exist" in e.lower() for e in errors):
            ok, errors = self._post("ledger", f"{name} (update existing)", xml.replace('ACTION="Create"', 'ACTION="Alter"', 1))
            note = "; ".join(x for x in (note, "it already existed, so its details were updated") if x)
        if not ok:
            self.report.ledgers_failed.append(f"{name}: {'; '.join(errors[:1])}")
            return {"ok": False, "error": "Tally refused it: " + ("; ".join(errors[:2]) or "no reason given")}
        if name not in self.report.ledgers_created:
            self.report.ledgers_created.append(name)
        return {"ok": True, "ledger": name, **({"note": note} if note else {})}

    def create_voucher(self, a: VoucherArgs) -> dict:
        when = as_date(a.date)
        if when is None:
            return {"ok": False, "error": f"date {a.date!r} must be YYYY-MM-DD"}
        label = f"{a.voucher_type} {as_text(a.number)} on {when.isoformat()}"
        if self.sheet is not None and self.sheet.dates and when not in self.sheet.dates:  # runs 5-7 moved dates
            return {"ok": False, "error": f"the sheet has no date {when.isoformat()}. Give each voucher its own "
                                         "date from the sheet, unchanged; the tool decides whether Tally accepts it."}
        if self.educational_mode and not educational_ok(when):
            if label not in self.report.skipped_educational:
                self.report.skipped_educational.append(label)
            return {"ok": False, "left_out": True,
                    "message": "Not posted: educational mode only takes the 1st, 2nd or 31st. Leave it out and go on."}
        entries = []
        for e in a.entries:
            amount = money(e.amount)
            if amount is None or amount <= 0:
                return {"ok": False, "error": f"{e.ledger}: amount must be a positive number (use side for Dr/Cr)"}
            entry = {"ledger": as_text(e.ledger), "amount": amount, "drcr": e.side}
            if as_text(e.bank_transaction_type):
                entry["bank"] = {"txn_type": e.bank_transaction_type, "inst_no": e.instrument_number,
                                 "inst_date": e.instrument_date, "favouring": e.favouring, "remarks": e.remarks,
                                 "cross_using": e.cross_using, "account_number": e.account_number,
                                 "bank_name": e.bank_name, "ifsc": e.ifsc}
            entries.append(entry)
        if len(entries) < 2:
            return {"ok": False, "error": "a voucher needs at least two entries"}
        dr = sum((x["amount"] for x in entries if x["drcr"] == "Dr"), Decimal(0))
        cr = sum((x["amount"] for x in entries if x["drcr"] == "Cr"), Decimal(0))
        if dr != cr:
            return {"ok": False, "error": f"not balanced: Dr total {dr}, Cr total {cr}"}
        known = self._ledgers()
        missing = sorted({x["ledger"] for x in entries if norm(x["ledger"]) not in known})
        if missing:
            return {"ok": False, "error": f"not in the company yet: {', '.join(missing)}. Create them first with create_ledger."}
        side = {"Payment": "Cr", "Receipt": "Dr"}.get(a.voucher_type)
        if side and not any(x["drcr"] == side and norm(known.get(norm(x["ledger"]), "")) in CASH_BANK_GROUPS
                            for x in entries):  # run 9 debited Cash in Payment vouchers (signed amounts read backwards)
            moves = "leaves" if a.voucher_type == "Payment" else "comes into"
            return {"ok": False, "error": f"in a {a.voucher_type} voucher money {moves} a cash or bank ledger, so one "
                                         f"must be {'credited (Cr)' if side == 'Cr' else 'debited (Dr)'}. Check the "
                                         "sides: in one signed amount column a negative amount is Cr."}
        clash = voucher_clash(self.lab.voucher_keys(), a.voucher_type, as_text(a.number))
        if clash:
            self.report.flags.append(f"voucher {label}: {clash}; not posted or renumbered")
            return {"ok": False, "needs_ca": True,
                    "message": f"Not posted: {clash}. Don't change its number; leave it out and go on."}
        key = (when, a.voucher_type, as_text(a.number))
        if key in self.posted:
            self.report.notes.append(f"the model tried to post {label} a second time; refused")
            return {"ok": False, "error": f"{label} is already posted"}
        ok, errors = self._post("voucher", label, voucher_xml(VoucherRec(when, a.voucher_type, as_text(a.number), entries)))
        if not ok:
            self.report.vouchers_failed.append(f"{label}: {'; '.join(errors[:1])}")
            return {"ok": False, "error": "Tally refused it: " + ("; ".join(errors[:2]) or "no reason given")}
        self.posted.add(key)
        self.report.vouchers_created.append(label)
        return {"ok": True, "voucher": label}

    def registry(self) -> ToolRegistry:
        return ToolRegistry([
            Tool("list_ledgers", "List the ledgers already in the company, with their groups.", NoArgs,
                 self.list_ledgers, effect="read"),
            Tool("create_ledger", "Create one ledger master in TallyPrime (adds details if it already exists). "
                 "The group must be one of Tally's groups, e.g. " + STANDARD_GROUPS + ".",
                 LedgerArgs, self.create_ledger, effect="sandbox"),
            Tool("create_voucher", "Create one voucher in TallyPrime.", VoucherArgs, self.create_voucher,
                 effect="sandbox"),
        ])


def _record_key(tool: str, args) -> tuple:
    a = args if isinstance(args, dict) else {}
    if tool == "create_ledger":
        return (tool, norm(a.get("name")))
    if tool == "create_voucher":
        return (tool, norm(a.get("voucher_type")), norm(a.get("number")))
    return (tool,)


def skipped_ledgers(steps, sheet: "SheetFacts | None", lab) -> list[str]:
    """Ledgers a ledger-master sheet names that are already in the company but were never sent to create_ledger
    (the step 2 trial skipped HDFC Bank, so its bank details never reached the copy; 2026-11-17)."""
    if sheet is None or sheet.dates:  # a sheet with dates holds vouchers, which name existing ledgers on purpose
        return []
    sent = {norm((s.args or {}).get("name")) for s in steps if s.tool == "create_ledger" and isinstance(s.args, dict)}
    return [f"- create_ledger was never called for {n!r}, which the sheet lists; it already exists, so send it "
            "with the sheet's details and the tool will add them"
            for n in lab.ledger_names() if norm(n) in sheet.texts and norm(n) not in sent]


def unfixed_errors(steps) -> list[str]:
    """Tool errors with no later success for the same record (needs_ca and left_out are answers, not errors)."""
    last: dict[tuple, tuple] = {}
    for s in steps:
        if s.tool == "list_ledgers":
            continue
        last[_record_key(s.tool, s.args)] = (s.args, s.result)
    out = []
    for (tool, *_), (args, res) in last.items():
        if res.get("ok") is False and not res.get("needs_ca") and not res.get("left_out"):
            out.append(f"- {tool} {json.dumps(args, ensure_ascii=False)[:300]} → {res.get('error', '')[:200]}")
    return out


class ModelSheetAgent:
    """Agent v2: the model reads the sheet and drives the Tally tools."""

    def __init__(self, llm, educational_mode: bool = True, max_tokens: int = 1500):
        self.llm = llm
        self.educational_mode = educational_mode
        self.max_tokens = max_tokens
        self.version = f"v2 (model drives Tally tools: {llm.model})"

    def _llm_for(self, path: Path, lab):
        return self.llm

    def import_file(self, path: Path, lab) -> ModelImportReport:
        report = ModelImportReport(file=path.name, kind="model-read", model=self.llm.model)
        text, n_rows = sheet_text(path)
        tools = TallyTools(lab, report, self.educational_mode, SheetFacts.read(path))
        llm = RecordingLLM(self._llm_for(path, lab))
        agent = Agent(llm, tools.registry(), system=SYSTEM, max_rounds=2 * n_rows + 10, max_tokens=self.max_tokens)
        try:
            result = agent.run(TASK, context=text)
        except LLMError as e:
            report.model_calls = llm.calls
            raise RuntimeError(f"{path.name}: the model stopped answering ({e})") from None
        steps = list(result.steps)
        unfixed = unfixed_errors(steps) + skipped_ledgers(steps, tools.sheet, lab)
        if unfixed and result.finished:  # runs 5-7: the model said 'done' with errors left; ask once to fix them
            report.notes.append(f"follow-up pass for {len(unfixed)} unfixed tool errors")
            try:
                again = agent.run(FOLLOW_UP, context=text + "\n\nFailed calls:\n" + "\n".join(unfixed))
            except LLMError as e:
                report.model_calls = llm.calls
                raise RuntimeError(f"{path.name}: the model stopped answering ({e})") from None
            steps += again.steps
            result = again
        report.answer, report.finished = result.answer, result.finished
        report.tool_calls = [{"tool": s.tool, "args": s.args, "result": s.result} for s in steps]
        report.model_calls = llm.calls
        return report


# ---------------------------------------------------------------- stand-in model for checking the tool layer

class ReplayLLM:
    """Replays agent v1's reading of a sheet as tool calls, one per reply. No model involved."""

    model = "replay of agent v1"

    def __init__(self, path: Path, lab):
        self.calls = self._plan(path, lab)

    @staticmethod
    def _ledger_args(led: LedgerRec) -> dict:
        f = led.fields
        args = {"name": led.name, "group": led.group, "aliases": led.aliases, "address_lines": led.addresses,
                "state": f.get("state", ""), "country": f.get("country", ""), "pincode": f.get("pincode", ""),
                "pan": f.get("pan", ""), "gstin": f.get("gstin", ""),
                "gst_registration_type": f.get("gst_registration_type", ""),
                "bank_account_holder": f.get("bank_holder", ""), "bank_account_number": f.get("bank_account", ""),
                "ifsc": f.get("bank_ifsc", ""), "bank_name": f.get("bank_name", ""), "branch": f.get("bank_branch", ""),
                "bank_ref_id": f.get("bank_ref", ""), "bank_transaction_type": f.get("bank_txn_type", ""),
                "opening_bills": [{"date": b["date"].isoformat() if b["date"] else "", "name": b["name"],
                                   "amount": str(b["amount"]), "side": b["drcr"]} for b in led.bills]}
        if led.opening:
            args["opening_balance"], args["opening_side"] = str(led.opening[0]), led.opening[1]
        return args

    def _plan(self, path: Path, lab) -> list[tuple[str, dict]]:
        report = ImportReport(file=path.name)
        header, rows = read_sheet(path)
        vcols, lcols = find_roles(header, VOUCHER_ROLES), find_roles(header, LEDGER_ROLES)
        judge = RuleJudge()
        if "ledger" in vcols and "date" in vcols:
            vouchers = parse_voucher_rows(rows, vcols, report)
        elif {"party", "date", "total"} <= vcols.keys():
            vouchers = parse_sales_columns(header, rows, vcols)
        elif "name" in lcols:
            return [("create_ledger", self._ledger_args(led)) for led in parse_ledgers(header, rows, lcols, judge, report)]
        else:
            return []
        groups = dict(lab.ledger_groups())
        plan: list[tuple[str, dict]] = [("list_ledgers", {})]
        for v in vouchers:
            vt = norm(v.vtype)
            for e in v.entries:
                if norm(e["ledger"]) in groups:
                    continue
                hint = ("Sundry Debtors" if (vt, e["drcr"]) in (("receipt", "Cr"), ("sales", "Dr")) else
                        "Sundry Creditors" if (vt, e["drcr"]) in (("payment", "Dr"), ("purchase", "Cr")) else None)
                group = judge.group_for(e["ledger"], hint)
                groups[norm(e["ledger"])] = group
                plan.append(("create_ledger", {"name": e["ledger"], "group": group}))
        for v in vouchers:
            vtype = v.vtype or SheetImportAgent._voucher_type(v, groups)
            entries = []
            for e in v.entries:
                entry = {"ledger": e["ledger"], "amount": str(e["amount"]), "side": e["drcr"]}
                bank = e.get("bank")
                if bank:
                    entry.update({"bank_transaction_type": as_text(bank.get("txn_type")),
                                  "instrument_number": as_text(bank.get("inst_no")),
                                  "instrument_date": (as_date(bank.get("inst_date")).isoformat()
                                                      if as_date(bank.get("inst_date")) else ""),
                                  "favouring": as_text(bank.get("favouring")), "remarks": as_text(bank.get("remarks")),
                                  "cross_using": as_text(bank.get("cross_using")),
                                  "account_number": as_text(bank.get("account_number")),
                                  "bank_name": as_text(bank.get("bank_name")), "ifsc": as_text(bank.get("ifsc"))})
                entries.append(entry)
            plan.append(("create_voucher", {"date": v.date.isoformat(), "voucher_type": vtype, "number": v.number,
                                            "entries": entries}))
        return plan

    def chat(self, messages, **kwargs) -> ChatReply:
        if not self.calls:
            return ChatReply("done", [], {})
        name, args = self.calls.pop(0)
        return ChatReply("", [{"function": {"name": name, "arguments": json.loads(json.dumps(args))}}], {})


class ReplaySheetAgent(ModelSheetAgent):
    def __init__(self, educational_mode: bool = True):
        super().__init__(ReplayLLM.__new__(ReplayLLM), educational_mode)
        self.version = "v2 tool layer, replaying agent v1's reading (no model)"

    def _llm_for(self, path: Path, lab):
        return ReplayLLM(path, lab)
