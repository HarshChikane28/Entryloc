"""Teaching memory: how Harsh and each CA teach the system without retraining the model.

- Every CA decision on a statement line is saved as an example. Similar past examples are shown to
  the model as guidance when it maps a new line.
- When the CA confirms a mapping, the line's pattern (the narration with numbers removed) becomes a rule,
  and the same pattern is mapped by code next time, without asking the model.
- If the CA books the same pattern to two different ledgers, the rule is switched off ("conflict"):
  the narration alone isn't enough to decide, so those lines always go to the model and the CA.
- All examples can be exported as fine-tuning data (JSONL) for a LoRA later, if prompting plateaus.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass
from decimal import Decimal
from typing import Sequence

from .ledgers import Ledger
from .store import Store, now_utc

MIN_SIMILARITY = 0.2


def narration_key(narration: str) -> str:
    """'NEFT-SHAH METALS-INV 2231' and 'NEFT-SHAH METALS-INV 0457' share the key 'NEFT SHAH METALS INV #'."""
    text = re.sub(r"[0-9]+", "#", narration.upper())
    text = re.sub(r"[^A-Z#]+", " ", text)
    text = re.sub(r"#(\s*#)+", "#", text)
    return " ".join(text.split())


def _tokens(key: str) -> set[str]:
    return {t for t in key.replace("#", " ").split() if len(t) >= 2}


@dataclass
class RuleUpdate:
    key: str
    drcr: str
    ledger: str
    confirmations: int
    status: str  # "active": applied by code next time · "conflict": always goes to the model and the CA


class Memory:
    def __init__(self, store: Store):
        self.store = store

    def rule_for(self, company_id: int, narration: str, drcr: str) -> str | None:
        with self.store.connect() as conn:
            row = conn.execute("SELECT ledger, status FROM rules WHERE company_id = ? AND key = ? AND drcr = ?",
                               (company_id, narration_key(narration), drcr)).fetchone()
        return row["ledger"] if row is not None and row["status"] == "active" else None

    def learn(self, company_id: int, narration: str, drcr: str, amount: Decimal, ledger: str,
              proposed: str | None, reviewer: str, note: str = "") -> RuleUpdate:
        """Record a CA decision: one more example, and a new or updated rule."""
        key, now = narration_key(narration), now_utc()
        with self.store.connect() as conn:
            conn.execute(
                "INSERT INTO examples (company_id, narration, drcr, amount, ledger, reviewer, was_correction, note, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (company_id, narration, drcr, str(amount), ledger, reviewer,
                 int(proposed is not None and proposed != ledger), note, now))
            row = conn.execute("SELECT ledger, confirmations, status FROM rules WHERE company_id = ? AND key = ? AND drcr = ?",
                               (company_id, key, drcr)).fetchone()
            if row is None:
                confirmations, status = 1, "active"
            elif row["ledger"] == ledger:
                confirmations, status = row["confirmations"] + 1, row["status"]
            else:
                confirmations, status = 1, "conflict"
            conn.execute(
                "INSERT INTO rules (company_id, key, drcr, ledger, confirmations, status, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?) "
                "ON CONFLICT (company_id, key, drcr) DO UPDATE SET ledger = excluded.ledger, "
                "confirmations = excluded.confirmations, status = excluded.status, updated_at = excluded.updated_at",
                (company_id, key, drcr, ledger, confirmations, status, now))
        return RuleUpdate(key, drcr, ledger, confirmations, status)

    def forget_rule(self, company_id: int, key: str, drcr: str) -> bool:
        with self.store.connect() as conn:
            cur = conn.execute("DELETE FROM rules WHERE company_id = ? AND key = ? AND drcr = ?", (company_id, key, drcr))
        return cur.rowcount > 0

    def rules(self, company_id: int) -> list[dict]:
        with self.store.connect() as conn:
            rows = conn.execute("SELECT key, drcr, ledger, confirmations, status, updated_at FROM rules "
                                "WHERE company_id = ? ORDER BY updated_at DESC", (company_id,)).fetchall()
        return [dict(r) for r in rows]

    def examples(self, company_id: int, limit: int = 5000) -> list[dict]:
        with self.store.connect() as conn:
            rows = conn.execute("SELECT id, narration, drcr, amount, ledger, reviewer, was_correction, note, created_at "
                                "FROM examples WHERE company_id = ? ORDER BY id DESC LIMIT ?", (company_id, limit)).fetchall()
        return [dict(r) for r in rows]

    def similar_examples(self, company_id: int, narration: str, drcr: str, k: int = 5) -> list[dict]:
        """The CA's past decisions on lines that look like this one (word overlap), most similar first."""
        target = _tokens(narration_key(narration))
        if not target:
            return []
        scored = []
        for ex in self.examples(company_id):
            words = _tokens(narration_key(ex["narration"]))
            if not words:
                continue
            score = len(target & words) / len(target | words) + (0.05 if ex["drcr"] == drcr else 0.0)
            if score >= MIN_SIMILARITY:
                scored.append((score, ex["id"], ex))
        scored.sort(key=lambda s: (s[0], s[1]), reverse=True)
        picked, seen = [], set()
        for _, _, ex in scored:
            marker = (narration_key(ex["narration"]), ex["drcr"], ex["ledger"])
            if marker not in seen:
                seen.add(marker)
                picked.append(ex)
            if len(picked) == k:
                break
        return picked

    def export_finetune(self, company_id: int, client_name: str, ledgers: Sequence[Ledger], bank_ledger: str) -> str:
        """Every CA decision as a chat-format training example (JSONL), for a LoRA fine-tune later."""
        from .mapping import build_system_prompt, build_user_prompt  # local import: mapping imports this module
        from .statements import StatementLine
        from datetime import date

        system = build_system_prompt(client_name, bank_ledger, ledgers)
        out = []
        for ex in reversed(self.examples(company_id)):
            amount = Decimal(ex["amount"])
            line = StatementLine(0, date.fromisoformat(ex["created_at"][:10]), ex["narration"],
                                 amount if ex["drcr"] == "Dr" else Decimal("0.00"),
                                 amount if ex["drcr"] == "Cr" else Decimal("0.00"))
            answer = {"ledger": ex["ledger"], "reason": ex["note"] or "as the CA decided"}
            out.append(json.dumps({"messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": build_user_prompt(line, [])},
                {"role": "assistant", "content": json.dumps(answer, ensure_ascii=False)},
            ]}, ensure_ascii=False))
        return "\n".join(out) + ("\n" if out else "")
