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


def build_system_prompt(client_name: str, bank_ledger: str, ledgers: Sequence[Ledger]) -> str:
    # Kept identical for every line of a client, so Ollama can reuse its cache of this prompt between calls.
    listing = "\n".join(f"- {led.name}" + (f" ({led.group})" if led.group else "")
                        for led in ledgers if led.name != bank_ledger)
    return (
        "You are an accounting assistant in an Indian chartered accountant's office.\n"
        "Task: map one bank statement line to exactly one ledger from the client's ledger list.\n"
        '- "Dr" means money paid out of the bank account; "Cr" means money received into it.\n'
        "- Amounts use Indian digit grouping (1,18,000 means one lakh eighteen thousand).\n"
        f'- Pick a ledger only when the narration makes it clear. If a CA would have to ask the client, answer "{ASK_CA}".\n'
        '- Reply only with JSON: {"ledger": "<exact name from the list, or ' + ASK_CA + '>", "reason": "<at most 15 words>"}\n\n'
        f"Client: {client_name}\nBank account of this statement: {bank_ledger}\nLedger list:\n{listing}"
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
    source: str          # "rule" | "model" | "none"
    needs_review: bool
    reason: str = ""
    examples: list[str] = field(default_factory=list)


class LedgerMapper:
    def __init__(self, llm: LLM | None, memory: Memory, company_id: int, client_name: str,
                 ledgers: Sequence[Ledger], bank_ledger: str, *, use_rules: bool = True, k_examples: int = 5):
        self.llm = llm
        self.memory = memory
        self.company_id = company_id
        self.bank_ledger = bank_ledger
        self.use_rules = use_rules
        self.k_examples = k_examples
        self.allowed = [led.name for led in ledgers if led.name != bank_ledger]
        self.system = build_system_prompt(client_name, bank_ledger, ledgers)
        self.schema = {
            "type": "object",
            "properties": {"ledger": {"type": "string", "enum": [*self.allowed, ASK_CA]},
                           "reason": {"type": "string"}},
            "required": ["ledger", "reason"],
        }

    def map_line(self, line: StatementLine) -> Mapping:
        if self.use_rules:
            ledger = self.memory.rule_for(self.company_id, line.narration, line.drcr)
            if ledger in self.allowed:
                return Mapping(ledger, "rule", False, "same pattern as a mapping the CA confirmed")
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
        ledger = str(answer.get("ledger", "")).strip()
        reason = str(answer.get("reason", "")).strip()
        if ledger == ASK_CA:
            return Mapping(None, "model", True, reason or "the narration isn't clear enough", shown)
        if ledger not in self.allowed:
            return Mapping(None, "model", True, f"the model answered {ledger!r}, which isn't in the ledger list", shown)
        return Mapping(ledger, "model", True, reason, shown)
