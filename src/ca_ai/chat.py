"""Ask Entryloc: a read-only chat over a client's data and the app's own help (feature 2, Harsh 2026-12-16).

The model picks typed tools; code reads the database and returns the facts. The chat can't post, approve or
change anything: every tool here is "read" or "compute" (a test checks this). Any figure in an answer that
appears in no tool result and not in the question is flagged as unverified, so a made-up number can't pass
as a fact.

Speed (measured 2026-12-16, Ministral 3 8B on 4 CPU cores): reading the prompt runs at about 11 tokens/s and
writing at about 4, so the prompt is kept stable for Ollama's prompt cache. Ministral's template puts the tool list
just before the last user message, so earlier turns go inside the new question (not as separate messages): the
system prompt and tool list then stay the same from question to question and are read once. warm_up() reads them
before the first question; results are compact JSON; answers are short.

Step (b) of the feature, search and summaries over the client's documents, starts here with the statements
Entryloc holds (find_entries, statement_summary). It searches words, not meaning; a local embedding index
can come later if this isn't enough.
"""
from __future__ import annotations

import json
import math
import os
import re
import time
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any, Callable, Sequence, Union

from pydantic import BaseModel, Field

from .agent import Agent, Tool, ToolExample, ToolRegistry
from .audit import AuditLog
from .llm import LLM
from .memory import Memory
from .store import Batch, BatchLine, Company, Store
from .tools import builtin_tools

CHAT_BUILTINS = {"calculate", "find_ledger"}  # the GST tools stay in /ask: fewer tools, a shorter prompt, a faster answer

HELP_FILE = Path(__file__).parent / "teach" / "app_help.md"
# The user guide is read from the repo on every question, so a change to the guide reaches the chat at once.
# (The engine is installed from the repo with `pip install -e`, as the guide says.) CA_AI_USER_GUIDE overrides it.
USER_GUIDE = Path(os.environ.get("CA_AI_USER_GUIDE") or Path(__file__).resolve().parents[2] / "docs" / "USER_GUIDE.md")
HELP_SECTION_CHARS = 1600  # per section given to the model: enough for a step or a table, short enough to stay fast
HELP_STOPWORDS = {"the", "and", "for", "you", "your", "can", "how", "what", "does", "this", "that", "with", "are",
                  "is", "do", "i", "my", "it", "to", "of", "in", "on", "a", "an", "be", "or", "if", "when", "where",
                  "which", "who", "why", "use", "using", "entryloc", "there", "have", "has", "will", "should"}
MAX_HISTORY = 8      # earlier chat turns sent with a question
MAX_TURN_CHARS = 2000
MAX_ROWS = 20        # rows a tool returns at most; totals always cover every match
CHAT_ROUNDS = 5
ANSWER_TOKENS = 300

CHAT_SYSTEM = (
    "You are Ask Entryloc, the assistant inside Entryloc, an app that turns a client's bank statements into "
    "Tally entries.\n"
    "- You answer questions about the selected client's statements, entries, ledger totals and learned rules, "
    "the activity log, and how the app works.\n"
    "- Get every fact and number from the tools. Never guess a number or make up an entry. If the tools find "
    "nothing, say so.\n"
    "- For questions about setting up or using the app, problems and error messages, its AI model, cloud AI or "
    "privacy, call app_help (the user guide).\n"
    "- You can only read. You cannot post, approve, review or change anything: tell the user where in the app "
    "to do it.\n"
    "- Say which statement (its number and file) and which lines an answer comes from.\n"
    "- Dates are YYYY-MM-DD. Use the calculate tool for any arithmetic the other tools don't do.\n"
    "- For what was paid to or received from someone, or for something (electricity, rent, a party), use "
    "find_entries or ledger_totals, never statement_summary.\n"
    "- Answer in plain text, at most three short lines, or a short list with '-' at the start of each line. "
    "No Markdown, no tables."
)

STATUS_WORDS = {
    "mapping": "being mapped by the model",
    "proposed": "waiting for the CA's review",
    "shadow_posted": "posted to the copy company, waiting for approval",
    "approved": "approved, not yet posted to the real books",
    "posted": "posted to the real books",
    "post_failed": "posting to the real books failed",
}
QUIET_ACTIONS = {"tool_call", "agent_answer", "agent_gave_up"}  # the chat's own steps: not useful in searches

Number = Union[str, int, float]


# ---- tool arguments (described for the model; every field is optional unless needed)
class ListStatementsArgs(BaseModel):
    month: str | None = Field(None, description="Only statements with lines in this month, as YYYY-MM, e.g. 2026-03")
    file_text: str | None = Field(None, description="Part of the statement's file name, e.g. 'hdfc' or 'march'")


class FindEntriesArgs(BaseModel):
    text: str | None = Field(None, description="Words to find in the narration or reference, e.g. 'electricity' "
                                               "or 'ravi textiles'")
    ledger: str | None = Field(None, description="Part of the ledger name the line is mapped to, e.g. 'rent'")
    date_from: str | None = Field(None, description="First date, YYYY-MM-DD")
    date_to: str | None = Field(None, description="Last date, YYYY-MM-DD")
    min_amount: Number | None = Field(None, description="Smallest amount, plain number, e.g. 10000")
    max_amount: Number | None = Field(None, description="Largest amount, plain number")
    direction: str | None = Field(None, description="'withdrawal' (money paid out) or 'deposit' (money received)")
    statement_id: int | None = Field(None, description="Only this statement")


class LedgerTotalsArgs(BaseModel):
    ledger: str | None = Field(None, description="Part of a ledger name; leave out for every ledger")
    date_from: str | None = Field(None, description="First date, YYYY-MM-DD")
    date_to: str | None = Field(None, description="Last date, YYYY-MM-DD")
    statement_id: int | None = Field(None, description="Only this statement")


class StatementArgs(BaseModel):
    statement_id: int = Field(description="The statement's number, from list_statements")


class ActivityArgs(BaseModel):
    text: str | None = Field(None, description="Words to find, e.g. a reviewer's name, a ledger or 'approved'")
    limit: int = Field(10, description="How many entries, newest first (at most 20)")


class RulesArgs(BaseModel):
    text: str | None = Field(None, description="Part of a narration pattern or ledger name; leave out for all")


class HelpArgs(BaseModel):
    question: str = Field(description="What the user wants to know about the app, in a few words")


class NoArgs(BaseModel):
    pass


# ---- small helpers
def _money(value: Decimal) -> str:
    return f"{value:.2f}"


def _date(text: str | None, field: str) -> date | None:
    if text is None or not str(text).strip():
        return None
    try:
        return date.fromisoformat(str(text).strip())
    except ValueError:
        raise ValueError(f"{field} must be a date written YYYY-MM-DD, not {text!r}") from None


def _month(text: str | None) -> tuple[date, date] | None:
    if text is None or not str(text).strip():
        return None
    m = re.fullmatch(r"\s*(\d{4})-(\d{1,2})\s*", str(text))
    if not m or not 1 <= int(m.group(2)) <= 12:
        raise ValueError(f"month must be written YYYY-MM, not {text!r}")
    first = date(int(m.group(1)), int(m.group(2)), 1)
    nxt = date(first.year + (first.month == 12), first.month % 12 + 1, 1)
    return first, nxt - timedelta(days=1)


def _amount(value: Number | None, field: str) -> Decimal | None:
    if value is None or str(value).strip() == "":
        return None
    try:
        return Decimal(str(value).replace(",", "").strip())
    except InvalidOperation:
        raise ValueError(f"{field} must be a plain number, not {value!r}") from None


def _direction(text: str | None) -> str | None:
    t = (text or "").strip().lower()
    if not t or t in ("any", "both", "all"):
        return None
    if any(w in t for w in ("with", "debit", "paid", "pay", "out", "dr")):
        return "Dr"
    if any(w in t for w in ("dep", "credit", "receiv", "in", "cr")):
        return "Cr"
    raise ValueError("direction must be 'withdrawal' or 'deposit'")


def _words(text: str) -> list[str]:
    return [w for w in re.findall(r"[a-z0-9]+", text.lower()) if w]


def _line_state(ln: BatchLine) -> str:
    if ln.reviewed_by:
        return "reviewed"
    if ln.source == "pending":
        return "not mapped yet"
    if not ln.ledger:
        return "left for the CA"
    return "suggested, not reviewed"


def _row(batch: Batch, ln: BatchLine) -> dict:
    return {"statement_id": batch.id, "line_no": ln.line_no, "date": ln.date.isoformat(),
            "narration": ln.narration, "withdrawal": _money(ln.debit) if ln.debit > 0 else "",
            "deposit": _money(ln.credit) if ln.credit > 0 else "", "ledger": ln.ledger or "", "state": _line_state(ln)}


def _plain(markdown: str) -> str:
    """Markdown to plain text for the model: links keep their words, table bars and marks go."""
    t = re.sub(r"\[([^\]]+)\]\([^)]*\)", r"\1", markdown)
    t = re.sub(r"(?m)^\s*\|?\s*-{3,}.*$", "", t)              # table separator rows
    t = t.replace("|", " ").replace("**", "").replace("`", "")
    t = re.sub(r"(?m)^\s*>\s?", "", t)
    t = re.sub(r"(?m)^```\w*\s*$", "", t)
    return " ".join(t.split())


def help_sections(path: Path = HELP_FILE, source: str = "App help") -> list[tuple[str, str, str]]:
    """(source, title, text) for each section of a help file. "# " starts a section in the app help; "## " and
    "### " in the user guide (a "### " title is prefixed with its "## " title)."""
    if not path.exists():
        return []
    text = path.read_text(encoding="utf-8")
    sections, parent = [], ""
    for block in re.split(r"(?m)^(?=#{1,3} )", text):
        head, _, body = block.partition("\n")
        level = len(head) - len(head.lstrip("#"))
        title = head.lstrip("#").strip()
        if not title or level == 0:
            continue
        if level == 1 and source != "App help":  # the guide's own title and intro
            parent = ""
        elif level == 2:
            parent = title
        elif level == 3 and parent:
            title = f"{parent} > {title}"
        rows = [r for r in body.splitlines() if r.strip().startswith("|") and not re.match(r"^\s*\|?\s*-{3,}", r)]
        plain = _plain(body)
        if plain:
            sections.append((source, title, plain))
        # Each table row is also a small section of its own (e.g. one problem and its fix), so a question about
        # one row finds it without the rest of the table drowning it out.
        if len(rows) >= 4:
            for row in rows[1:]:
                cells = [_plain(c) for c in row.strip().strip("|").split("|")]
                if cells and cells[0]:
                    sections.append((source, f"{title} > {cells[0]}", " ".join(c for c in cells if c)))
    return sections


def all_help_sections(help_path: Path = HELP_FILE, guide_path: Path | None = None) -> list[tuple[str, str, str]]:
    return help_sections(help_path, "App help") + help_sections(guide_path or USER_GUIDE, "User guide")


def _stem(word: str) -> str:
    """A rough word root, so "printing", "printed" and "prints" all match "print"."""
    if len(word) > 5 and word.endswith("ing"):
        return word[:-3]
    if len(word) > 4 and word.endswith("ed"):
        return word[:-2]
    return word[:-1] if len(word) > 3 and word.endswith("s") else word


# ---- the tools
class ChatData:
    """Read-only views of one client's data, shaped for the model."""

    def __init__(self, store: Store, audit: AuditLog, memory: Memory, company: Company,
                 model_info: Callable[[], dict] | None = None, help_path: Path = HELP_FILE,
                 guide_path: Path | None = None):
        self.store, self.audit, self.memory, self.company = store, audit, memory, company
        self.model_info = model_info
        self.sections = all_help_sections(help_path, guide_path)  # read now: the latest guide, every question

    def _batches(self) -> list[Batch]:
        return self.store.list_batches(self.company.id)

    def _batch(self, statement_id: int) -> Batch:
        for b in self._batches():
            if b.id == statement_id:
                return b
        raise ValueError(f"this client has no statement {statement_id}; call list_statements")

    def _lines(self, statement_id: int | None = None) -> list[tuple[Batch, BatchLine]]:
        batches = [self._batch(statement_id)] if statement_id is not None else self._batches()
        return [(b, ln) for b in batches for ln in self.store.get_lines(b.id)]

    def list_statements(self, a: ListStatementsArgs) -> dict:
        month = _month(a.month)
        out = []
        for b in self._batches():
            if a.file_text and a.file_text.lower() not in b.source_file.lower():
                continue
            lines = self.store.get_lines(b.id)
            dates = [ln.date for ln in lines]
            if month and not any(month[0] <= d <= month[1] for d in dates):
                continue
            out.append({"statement_id": b.id, "file": b.source_file, "bank_ledger": b.bank_ledger,
                        "status": STATUS_WORDS.get(b.status, b.status), "imported": b.created_at[:10],
                        "first_date": min(dates).isoformat() if dates else "",
                        "last_date": max(dates).isoformat() if dates else "", "lines": len(lines),
                        "withdrawals": _money(sum((ln.debit for ln in lines), Decimal(0))),
                        "deposits": _money(sum((ln.credit for ln in lines), Decimal(0))),
                        "reviewed_lines": sum(bool(ln.reviewed_by) for ln in lines)})
        return {"client": self.company.name, "statements": out, "count": len(out)}

    def find_entries(self, a: FindEntriesArgs) -> dict:
        words = _words(a.text or "")
        ledger = (a.ledger or "").strip().lower()
        d_from, d_to = _date(a.date_from, "date_from"), _date(a.date_to, "date_to")
        lo, hi = _amount(a.min_amount, "min_amount"), _amount(a.max_amount, "max_amount")
        drcr = _direction(a.direction)
        hits = []
        for b, ln in self._lines(a.statement_id):
            hay = f"{ln.narration} {ln.reference}".lower()
            if words and not all(w in hay for w in words):
                continue
            if ledger and ledger not in (ln.ledger or "").lower():
                continue
            if (d_from and ln.date < d_from) or (d_to and ln.date > d_to):
                continue
            if (lo is not None and ln.amount < lo) or (hi is not None and ln.amount > hi):
                continue
            if drcr and ln.drcr != drcr:
                continue
            hits.append((b, ln))
        hits.sort(key=lambda h: (h[1].date, h[0].id, h[1].line_no))
        shown = hits[:MAX_ROWS]
        return {"matches": [_row(b, ln) for b, ln in shown], "total_matches": len(hits),
                "files": {b.id: b.source_file for b, _ in shown},
                "shown": min(len(hits), MAX_ROWS),
                "total_withdrawals": _money(sum((ln.debit for _, ln in hits), Decimal(0))),
                "total_deposits": _money(sum((ln.credit for _, ln in hits), Decimal(0)))}

    def ledger_totals(self, a: LedgerTotalsArgs) -> dict:
        part = (a.ledger or "").strip().lower()
        d_from, d_to = _date(a.date_from, "date_from"), _date(a.date_to, "date_to")
        groups: dict[str, dict] = {}
        total = reviewed = 0
        for _, ln in self._lines(a.statement_id):
            if (d_from and ln.date < d_from) or (d_to and ln.date > d_to):
                continue
            name = ln.ledger or "(no ledger yet)"
            if part and part not in name.lower():
                continue
            g = groups.setdefault(name, {"ledger": name, "lines": 0, "withdrawals": Decimal(0), "deposits": Decimal(0)})
            g["lines"] += 1
            g["withdrawals"] += ln.debit
            g["deposits"] += ln.credit
            total += 1
            reviewed += bool(ln.reviewed_by)
        rows = sorted(groups.values(), key=lambda g: g["withdrawals"] + g["deposits"], reverse=True)
        return {"ledgers": [{**g, "withdrawals": _money(g["withdrawals"]), "deposits": _money(g["deposits"])}
                            for g in rows[:15]],
                "ledgers_found": len(rows), "lines": total, "reviewed_lines": reviewed,
                "note": "Totals use each line's current ledger, reviewed or not."}

    def statement_summary(self, a: StatementArgs) -> dict:
        b = self._batch(a.statement_id)
        lines = self.store.get_lines(b.id)
        dates = [ln.date for ln in lines]
        top = self.ledger_totals(LedgerTotalsArgs(statement_id=b.id))["ledgers"][:5]
        left = [ln for ln in lines if _line_state(ln) == "left for the CA"]
        return {"statement_id": b.id, "file": b.source_file, "bank_ledger": b.bank_ledger,
                "status": STATUS_WORDS.get(b.status, b.status), "imported": b.created_at[:10],
                "first_date": min(dates).isoformat() if dates else "", "last_date": max(dates).isoformat() if dates else "",
                "lines": len(lines), "withdrawals": _money(sum((ln.debit for ln in lines), Decimal(0))),
                "deposits": _money(sum((ln.credit for ln in lines), Decimal(0))),
                "reviewed_lines": sum(bool(ln.reviewed_by) for ln in lines),
                "by_rule": sum(ln.source == "rule" for ln in lines), "by_name": sum(ln.source == "name" for ln in lines),
                "by_model": sum(ln.source == "model" for ln in lines), "left_for_ca": len(left),
                "five_biggest_ledgers": top,
                "note": "Only the five biggest ledgers are listed; use find_entries or ledger_totals for any other.",
                "lines_left_for_ca": [_row(b, ln) for ln in left[:10]],
                "import_problems": b.import_problems[:5], "approved_by": b.approved_by or ""}

    def search_activity(self, a: ActivityArgs) -> dict:
        mine = {b.id for b in self._batches()}
        words = _words(a.text or "")
        found = []
        for e in reversed(self.audit.entries()):
            if e.get("action") in QUIET_ACTIONS:
                continue
            d = e.get("details") or {}
            if "company_id" in d and d["company_id"] != self.company.id:
                continue
            if "batch_id" in d and d["batch_id"] not in mine:
                continue
            blob = json.dumps(e, ensure_ascii=False, default=str).lower()
            if words and not all(w in blob for w in words):
                continue
            found.append({"when": e.get("ts", "")[:16].replace("T", " "), "who": e.get("actor"),
                          "what": e.get("action"),
                          "details": json.dumps(d, ensure_ascii=False, default=str)[:240]})
            if len(found) >= max(1, min(a.limit, MAX_ROWS)):
                break
        return {"entries": found, "shown": len(found), "note": "Newest first; times are UTC."}

    def learned_rules(self, a: RulesArgs) -> dict:
        part = (a.text or "").strip().lower()
        rules = [r for r in self.memory.rules(self.company.id)
                 if not part or part in r["key"].lower() or part in r["ledger"].lower()]
        return {"rules": [{"narration_pattern": r["key"],
                           "direction": "withdrawal" if r["drcr"] == "Dr" else "deposit", "ledger": r["ledger"],
                           "times_confirmed": r["confirmations"],
                           "state": "applied by code" if r["status"] == "active" else "conflict: goes to the model and the CA"}
                          for r in rules[:MAX_ROWS]], "count": len(rules)}

    def model_status(self, _: NoArgs) -> dict:
        info = dict(self.model_info()) if self.model_info else {}
        info.pop("providers", None)
        info.pop("models", None)
        return {**info, "runs_on": "this PC", "cloud_ai": "planned, not available yet"}

    def app_help(self, a: HelpArgs) -> dict:
        """The two help sections that best match the question. Rare words count more than common ones, and a
        word in a section's title counts three times."""
        if not self.sections:
            return {"sections": [], "note": "No help text was found on this PC."}
        want = {_stem(w) for w in _words(a.question) if len(w) > 1 and w not in HELP_STOPWORDS}
        # a title counts by its own last part, so a table row doesn't also score its whole table's title
        docs = [({_stem(w) for w in _words(t.rsplit(" > ", 1)[-1])}, {_stem(w) for w in _words(b)})
                for _, t, b in self.sections]
        n = len(docs)
        idf = {w: math.log((n + 1) / (1 + sum(w in tw or w in bw for tw, bw in docs))) + 1 for w in want}
        scored = []
        for i, ((src, title, body), (tw, bw)) in enumerate(zip(self.sections, docs)):
            score = sum(idf[w] * (3 if w in tw else 1) for w in want if w in tw or w in bw)
            scored.append((score, -i, src, title, body))
        scored.sort(reverse=True)
        best: list = []
        for x in scored:  # the best two, never a section together with one of its own table rows
            if x[0] <= 0 or len(best) == 2:
                break
            if not any(x[3].startswith(b[3] + " > ") or b[3].startswith(x[3] + " > ") for b in best):
                best.append(x)
        best = best or scored[:1]
        return {"sections": [{"source": src, "title": t,
                              "text": body if len(body) <= HELP_SECTION_CHARS else body[:HELP_SECTION_CHARS] + " ..."}
                             for _, _, src, t, body in best]}

    def tools(self) -> list[Tool]:
        ledgers = self.store.get_ledgers(self.company.id)
        return [
            Tool("list_statements", "List the client's bank statements in Entryloc: number, file, dates, totals and "
                 "status. Use it to find a statement, e.g. the March statement.", ListStatementsArgs,
                 self.list_statements, effect="read"),
            Tool("find_entries", "Find statement lines by words in the narration (a payee, 'electricity', 'rent'), "
                 "ledger, dates, amount or direction. Use it for what was paid to or received from someone or for "
                 "something. Returns up to 20 lines plus the count and totals of every match.", FindEntriesArgs,
                 self.find_entries, effect="read"),
            Tool("ledger_totals", "Total withdrawals and deposits per ledger, optionally for one ledger, a date "
                 "range or one statement.", LedgerTotalsArgs, self.ledger_totals, effect="read"),
            Tool("statement_summary", "Overview of one statement: status, dates, totals, how far the review is, the "
                 "five biggest ledgers and the lines left for the CA. Not for a particular payee or expense.",
                 StatementArgs, self.statement_summary, effect="read"),
            Tool("search_activity", "Search the activity log (reviews, approvals, postings, model changes) for this "
                 "client, newest first.", ActivityArgs, self.search_activity, effect="read"),
            Tool("learned_rules", "The rules Entryloc has learned from the CA's decisions for this client.",
                 RulesArgs, self.learned_rules, effect="read"),
            Tool("model_status", "Which AI model Entryloc uses now, where it runs and whether it is answering.",
                 NoArgs, self.model_status, effect="read"),
            Tool("app_help", "Entryloc's user guide and help: setting up (TallyPrime, the AI model, the engine), the "
                 "first statement step by step, what to do when something goes wrong, how the app works, the copy "
                 "company, approving, learning, voucher "
                 "numbers, the AI model, cloud AI and privacy.", HelpArgs, self.app_help, effect="read"),
            *(t for t in builtin_tools(ledgers) if t.name in CHAT_BUILTINS),
        ]


# ---- checking the answer's figures
_NUM = re.compile(r"(?<![\w.])\d[\d,]*(?:\.\d+)?")


def _numbers(text: str) -> list[tuple[str, Decimal]]:
    out = []
    for m in _NUM.finditer(text or ""):
        raw = m.group(0).rstrip(",")
        try:
            out.append((raw, Decimal(raw.replace(",", ""))))
        except InvalidOperation:
            continue
    return out


def _facts(node: Any, into: set[Decimal]) -> set[Decimal]:
    if isinstance(node, dict):
        for v in node.values():
            _facts(v, into)
    elif isinstance(node, (list, tuple)):
        for v in node:
            _facts(v, into)
    elif isinstance(node, bool):
        pass
    elif isinstance(node, (int, float, Decimal)):
        into.add(Decimal(str(node)))
    elif isinstance(node, str):
        into.update(v for _, v in _numbers(node))
    return into


def unverified_figures(answer: str, results: Sequence[Any], said: Sequence[str] = ()) -> list[str]:
    """Figures in the answer (100 or more, or with decimals; years left out) found in no tool result and in
    nothing the user said."""
    known: set[Decimal] = set()
    for r in results:
        _facts(r, known)
    for text in said:
        _facts(text, known)
    flagged = []
    for raw, value in _numbers(answer):
        small = value < 100 and "." not in raw
        year = "." not in raw and "," not in raw and 1900 <= value <= 2100
        if small or year or value in known or raw in flagged:
            continue
        flagged.append(raw)
    return flagged


def clean_history(history: Sequence[dict] | None) -> list[dict]:
    turns = [{"role": t.get("role"), "content": str(t.get("content") or "")[:MAX_TURN_CHARS]}
             for t in (history or []) if t.get("role") in ("user", "assistant") and str(t.get("content") or "").strip()]
    return turns[-MAX_HISTORY:]


def with_history(question: str, turns: Sequence[dict]) -> str:
    """Earlier turns go inside the new question, so the system prompt and tool list before it stay cached."""
    if not turns:
        return question
    lines = [f"{'User' if t['role'] == 'user' else 'Entryloc'}: {t['content']}" for t in turns]
    return "Earlier in this conversation:\n" + "\n".join(lines) + f"\n\nNew question: {question}"


def warm_up(llm: LLM, data: ChatData) -> bool:
    """Send the chat's fixed prompt (system prompt + tool list) once, so the model server has read and cached it
    before the first question. Returns False if the model didn't answer; never raises."""
    registry = ToolRegistry(data.tools())
    try:
        llm.chat([{"role": "system", "content": CHAT_SYSTEM}, {"role": "user", "content": "Reply: ok"}],
                 tools=registry.schemas(), max_tokens=1)
        return True
    except Exception:  # a warm-up is only a head start
        return False


def run_chat(llm: LLM, data: ChatData, question: str, history: Sequence[dict] | None = None,
             audit: AuditLog | None = None, examples: Sequence[ToolExample] = (), today: date | None = None) -> dict:
    turns = clean_history(history)
    registry = ToolRegistry(data.tools())
    assert all(t.effect in ("read", "compute") for t in (registry.get(n) for n in registry.names())), \
        "the chat may only read"
    agent = Agent(llm, registry, audit, examples, max_rounds=CHAT_ROUNDS, system=CHAT_SYSTEM,
                  max_tokens=ANSWER_TOKENS, compact=True)
    context = (f"Client: {data.company.name}. Today's date: {(today or date.today()).isoformat()}. "
               f"Statements in Entryloc for this client: {len(data._batches())}.")
    started = time.monotonic()
    result = agent.run(with_history(question, turns), context=context)
    seconds = round(time.monotonic() - started, 1)
    results = [s.result for s in result.steps]
    sources: dict[int, str] = {}

    def collect(node: Any) -> None:
        if isinstance(node, dict):
            if isinstance(node.get("statement_id"), int) and node.get("file"):
                sources.setdefault(node["statement_id"], node["file"])
            if isinstance(node.get("files"), dict):
                for sid, name in node["files"].items():
                    sources.setdefault(int(sid), name)
            for v in node.values():
                collect(v)
        elif isinstance(node, list):
            for v in node:
                collect(v)

    for r in results:
        collect(r)
    answer = result.answer if result.finished else ""
    if not answer:
        answer = ("I couldn't finish working that out. Try asking more simply, or name the statement, ledger or "
                  "dates you mean.")
    said = [question] + [t["content"] for t in turns if t["role"] == "user"]
    return {"answer": answer, "finished": result.finished and bool(result.answer), "seconds": seconds,
            "unverified_figures": unverified_figures(answer, results, said),
            "sources": [{"statement_id": k, "file": v} for k, v in sorted(sources.items())],
            "steps": [{"tool": s.tool, "args": s.args, "result": s.result} for s in result.steps],
            "model": getattr(llm, "model", None)}
