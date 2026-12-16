"""Ledger mapping: rules the CA has confirmed first, then the local model, guided by the CA's past decisions.

Every mapping the model makes is flagged for CA review. In the 2026-11-05 test both models said they were
95–100% sure even when wrong, so the model's own confidence is not asked for and not trusted.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Sequence

from .ledgers import Ledger
from .llm import LLM, LLMError
from .memory import Memory
from .money import format_inr
from .statements import StatementLine

ASK_CA = "ASK CA"
NEW_LEDGER = "NEW LEDGER"


def build_system_prompt(client_name: str, bank_ledger: str, ledgers: Sequence[Ledger],
                        groups: Sequence[str] = ()) -> str:
    # Kept identical for every line of a client, so Ollama can reuse its cache of this prompt between calls.
    listing = "\n".join(f"- {led.name}" + (f" ({led.group})" if led.group else "")
                        for led in ledgers if led.name != bank_ledger)
    return (
        "You are an accounting assistant in an Indian chartered accountant's office.\n"
        "Task: map one bank statement line to exactly one ledger from the client's ledger list.\n"
        '- "Dr" means money paid out of the bank account; "Cr" means money received into it.\n'
        "- Amounts use Indian digit grouping (1,18,000 means one lakh eighteen thousand).\n"
        f'- Pick a ledger only when the narration makes it clear. If a CA would have to ask the client, answer "{ASK_CA}".\n'
        + (f'- If the narration clearly names a party or expense that has no ledger in the list, answer "{NEW_LEDGER}" '
           'with "new_name" copied exactly from the narration (letters as written, no invented words) and "new_group" '
           'from the groups below. Money paid to a supplier: Sundry Creditors; money from a customer: Sundry Debtors.\n'
           if groups else '')
        + '- Reply only with JSON: {"ledger": "<exact name from the list, or ' + ASK_CA
        + (f', or {NEW_LEDGER}' if groups else '') + '>", "reason": "<at most 15 words>"'
        + (', "new_name": "<only for a new ledger>", "new_group": "<only for a new ledger>"' if groups else '')
        + '}\n\n'
        f"Client: {client_name}\nBank account of this statement: {bank_ledger}\nLedger list:\n{listing}"
        + ("\n\nGroups for a new ledger: " + ", ".join(groups) if groups else "")
    )


def build_user_prompt(line: StatementLine, examples: Sequence[dict]) -> str:
    parts = []
    if examples:
        parts.append("The CA's past decisions on similar lines (follow them when this line matches):")
        parts += [f'- "{ex["narration"]}" | {ex["drcr"]} → {ex["ledger"]}' for ex in examples]
        parts.append("")
    parts.append(f'Line to map: "{line.narration}" | {line.drcr} | Rs {format_inr(line.amount)} | {line.date.isoformat()}')
    return "\n".join(parts)


def parse_json_object(text: str) -> dict:
    try:
        value = json.loads(text)
        return value if isinstance(value, dict) else {}
    except (json.JSONDecodeError, TypeError):
        match = re.search(r"\{.*\}", text or "", re.S)
        if match:
            try:
                value = json.loads(match.group(0))
                return value if isinstance(value, dict) else {}
            except json.JSONDecodeError:
                pass
    return {}


@dataclass
class Mapping:
    ledger: str | None   # None: no ledger yet (the model asked for a CA decision, or failed)
    source: str          # "rule" | "name" (the line names a listed ledger) | "model" | "none"
    needs_review: bool
    reason: str = ""
    examples: list[str] = field(default_factory=list)
    new_ledger: dict | None = None  # {"name", "group"} when the model proposes a ledger that isn't in the list


PAYMENT_WORDS = {"cheque", "cheque/dd", "chq", "dd", "neft", "rtgs", "imps", "upi", "ecs", "nach", "ach",
                 "inter bank transfer", "bank transfer", "transfer", "online", "net banking", "atm",
                 "cash", "cash deposit", "by clearing", "to clearing", "clearing", "bacs", "faster payment",
                 "direct debit", "standing order", "card", "pos"}


def is_bank_name(part: str) -> bool:
    """'HDFC Bank', 'Kotak Mahindra Bank (India)', 'Bank of Baroda', 'DBS (India)', 'XYZ Bank Ltd' are banks;
    'Bank Charges' and 'Bank Interest' are not (2026-11-17: the first cleaner dropped 'Bank Charges')."""
    p = " ".join(part.split()).casefold()
    return (p.endswith("(india)") or p.startswith("bank of ")
            or re.search(r"\bbank(\s+(ltd\.?|limited|plc|n\.?a\.?))?$", p) is not None)


def clean_party_name(name: str) -> str:
    """Strip payment words and bank names from a proposed ledger name (2026-11-17: the model proposed
    'Cheque - Rent' and 'Candles and Matches - HDFC Bank'). The name is split on ' - '; a part that is a payment
    word or a bank's name (see is_bank_name) is dropped. If nothing would be left, the name is kept as it was."""
    parts = [p.strip() for p in re.split(r"\s+-\s+", name) if p.strip()]
    keep = [p for p in parts if p.casefold() not in PAYMENT_WORDS and not is_bank_name(p)
            and not re.fullmatch(r"[0-9/ ]+", p)]
    return " - ".join(keep) if keep else name


def named_in_line(narration: str) -> str | None:
    """What a structured bank line names once payment words, bank names and numbers are taken out
    ('Cheque/DD - BMS Mart - Kotak Mahindra Bank (India)' → 'BMS Mart'). None when nothing was taken out (a free-text
    line such as 'NEFT-RAJESH TRADERS-INV 77') or nothing is left."""
    text = " ".join(str(narration or "").split())
    named = clean_party_name(text)
    return named if named and named != text else None


class LedgerMapper:
    def __init__(self, llm: LLM | None, memory: Memory, company_id: int, client_name: str,
                 ledgers: Sequence[Ledger], bank_ledger: str, *, use_rules: bool = True, k_examples: int = 5,
                 groups: Sequence[str] = (), use_names: bool = True):
        """groups: the Tally groups a new ledger may go under; empty turns new-ledger proposals off.
        use_rules / use_names: False sends every line to the model (to score a model on its own)."""
        self.use_names = use_names
        self.groups = list(groups)
        self.existing = {led.name.casefold(): led.name for led in ledgers}
        self.llm = llm
        self.memory = memory
        self.company_id = company_id
        self.bank_ledger = bank_ledger
        self.use_rules = use_rules
        self.k_examples = k_examples
        self.allowed = [led.name for led in ledgers if led.name != bank_ledger]
        self.cash_bank = {led.name for led in ledgers if led.is_cash_or_bank}
        self.system = build_system_prompt(client_name, bank_ledger, ledgers, self.groups)
        choices = [*self.allowed, ASK_CA] + ([NEW_LEDGER] if self.groups else [])
        properties = {"ledger": {"type": "string", "enum": choices}, "reason": {"type": "string"}}
        if self.groups:
            properties["new_name"] = {"type": "string"}
            properties["new_group"] = {"type": "string", "enum": [*self.groups, ""]}
        self.schema = {"type": "object", "properties": properties, "required": ["ledger", "reason"]}

    def map_line(self, line: StatementLine) -> Mapping:
        if self.use_rules:
            ledger = self.memory.rule_for(self.company_id, line.narration, line.drcr)
            if ledger in self.allowed:
                return Mapping(ledger, "rule", False, "same pattern as a mapping the CA confirmed")
        named = named_in_line(line.narration)
        hit = self.existing.get(named.casefold()) if named and self.use_names else None
        if hit in self.allowed and hit not in self.cash_bank:  # the line names a ledger in the list
            return Mapping(hit, "name", True, f"the line names the ledger {hit!r}")
        if self.llm is None:
            return Mapping(None, "none", True, "no model available")
        examples = self.memory.similar_examples(self.company_id, line.narration, line.drcr, self.k_examples)
        shown = [f'{ex["narration"]} → {ex["ledger"]}' for ex in examples]
        messages = [{"role": "system", "content": self.system},
                    {"role": "user", "content": build_user_prompt(line, examples)}]
        try:
            reply = self.llm.chat(messages, schema=self.schema, max_tokens=200)
        except LLMError as e:
            return Mapping(None, "none", True, f"model error: {e}", shown)
        answer = parse_json_object(reply.content)
        note = self._second_look_note(line, named, str(answer.get("ledger", "")).strip())
        if note:  # one more try, told what the line names
            messages += [{"role": "assistant", "content": reply.content}, {"role": "user", "content": note}]
            try:
                answer = parse_json_object(self.llm.chat(messages, schema=self.schema, max_tokens=200).content)
            except LLMError as e:
                return Mapping(None, "none", True, f"model error: {e}", shown)
        ledger = str(answer.get("ledger", "")).strip()
        reason = str(answer.get("reason", "")).strip()
        if note and ledger in self.cash_bank and named and named.casefold() != ledger.casefold():
            return Mapping(None, "model", True, f"the line names {named!r}, but the model picked the bank or cash "
                           f"ledger {ledger!r}; the CA decides", shown)
        if ledger == NEW_LEDGER and self.groups:
            return self._new_ledger(line, answer, reason, shown)
        if ledger == ASK_CA:
            return Mapping(None, "model", True, reason or "the narration isn't clear enough", shown)
        if ledger not in self.allowed:
            return Mapping(None, "model", True, f"the model answered {ledger!r}, which isn't in the ledger list", shown)
        return Mapping(ledger, "model", True, reason, shown)

    def _second_look_note(self, line: StatementLine, named: str | None, ledger: str) -> str | None:
        """2026-11-17 demo run: the model booked 'Cheque/DD - BMS Mart - Kotak Mahindra Bank (India)' to Kotak Bank
        (the other party's bank) and 'Cheque - Bank Charges' to Interest Charges (no Bank Charges ledger in the
        list). Returns a note for a second try when the pick doesn't fit what the line names.

        Also (2026-11-17, run 2): the model said "ask the CA" on 72 of 168 lines that plainly name a party or an
        expense missing from the list ('Cheque - Rent', 'Cheque/DD - Alfa Provisions'). Such a line gets a second
        try that asks for a new-ledger proposal; the CA still approves every proposal."""
        from .new_ledgers import name_in_text

        if (ledger == ASK_CA and named and self.groups and named.casefold() not in self.existing
                and not is_bank_name(named)):
            return (f'You answered "{ASK_CA}", but the line names {named!r}, which is not in the ledger list. If '
                    f'{named!r} is a party (a customer or a supplier) or a kind of income or expense, answer '
                    f'"{NEW_LEDGER}" with new_name {named!r} and the group it belongs under; the CA approves every '
                    f'new ledger. Answer "{ASK_CA}" only if you cannot tell what kind of ledger it is. '
                    "Reply only with JSON as before.")
        if not named or ledger not in self.allowed or name_in_text(ledger, line.narration):
            return None
        if ledger in self.cash_bank:
            why = (f'You picked {ledger!r}, a bank or cash ledger. The line names {named!r}; a bank name in a '
                   'line is usually the other party\'s bank, not a transfer between the client\'s own accounts.')
        elif named.casefold() not in self.existing:
            why = (f'You picked {ledger!r}, but the line names {named!r}, which is not in the ledger list. A '
                   'similar-sounding ledger is not the same ledger.')
        else:
            return None
        options = f'answer "{NEW_LEDGER}" with new_name {named!r}' if self.groups else f'answer "{ASK_CA}"'
        return (f"{why} Check again: pick a ledger from the list only if it is the same thing as {named!r}; "
                f"otherwise {options}. Reply only with JSON as before.")

    def _new_ledger(self, line: StatementLine, answer: dict, reason: str, shown: list[str]) -> Mapping:
        """Check the model's proposal in code: the name must be in the line, the group one of Tally's."""
        from .new_ledgers import clean_name, name_in_text

        name = clean_party_name(clean_name(answer.get("new_name")))
        group = next((g for g in self.groups if g.casefold() == clean_name(answer.get("new_group")).casefold()), None)
        if group in ("Sundry Debtors", "Sundry Creditors"):  # the money's direction decides, not the model
            group = "Sundry Debtors" if line.drcr == "Cr" else "Sundry Creditors"
        if name.casefold() in self.existing:  # it is in the list after all
            return Mapping(self.existing[name.casefold()], "model", True, reason, shown)
        if not name or not name_in_text(name, line.narration):
            return Mapping(None, "model", True, f"the model proposed a new ledger {name!r}, which the line doesn't name",
                           shown)
        if group is None:
            return Mapping(None, "model", True, f"the model proposed {name!r} under a group Tally doesn't have", shown)
        return Mapping(None, "model", True, reason or "a party that isn't in the ledger list", shown,
                       {"name": name, "group": group})
