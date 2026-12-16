"""Golden-set evaluation: score the mapping pipeline (rules + model + teaching memory) on lines whose
correct ledger is known. Run it after every prompt, model or teaching change.

Folder layout (as in D:\\ca-ai\\testdata): ledgers*.csv/.xlsx and bank_lines*.csv/.xlsx with a
correct_ledger column. Files with TEMPLATE in the name are ignored.

Outcomes per line:
  correct          the right ledger
  wrong            a different ledger: would be posted wrongly if nobody reviewed it (the dangerous one)
  deferred         no ledger (the model asked the CA) although the answer was clear
  asked_correctly  the answer key says ASK CA, and the model asked
  missed_ask       the answer key says ASK CA, but the model picked a ledger (also dangerous)
"""
from __future__ import annotations

import tempfile
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Sequence

from .ledgers import Ledger, clean_ledgers, read_ledgers
from .llm import LLM
from .mapping import ASK_CA, LedgerMapper
from .memory import Memory
from .statements import StatementLine, read_statement
from .store import Store


def _files(folder: Path, prefix: str) -> list[Path]:
    return sorted(p for p in Path(folder).iterdir()
                  if p.is_file() and p.name.lower().startswith(prefix) and "template" not in p.name.lower()
                  and p.suffix.lower() in (".csv", ".xlsx", ".xlsm"))


def load_golden(folder: Path) -> tuple[list[Ledger], list[StatementLine]]:
    ledger_files, line_files = _files(folder, "ledgers"), _files(folder, "bank_lines")
    if not ledger_files:
        raise FileNotFoundError(f"no ledgers*.csv or .xlsx in {folder} (TEMPLATE files are ignored)")
    if not line_files:
        raise FileNotFoundError(f"no bank_lines*.csv or .xlsx in {folder} (TEMPLATE files are ignored)")
    ledgers = clean_ledgers(led for f in ledger_files for led in read_ledgers(f.read_bytes(), f.name))
    lines: list[StatementLine] = []
    for f in line_files:
        lines += [ln for ln in read_statement(f.read_bytes(), f.name).lines if ln.expected_ledger]
    return ledgers, lines


def default_bank_ledger(ledgers: Sequence[Ledger]) -> str | None:
    return next((led.name for led in ledgers if led.group.strip().lower() == "bank accounts"), None)


@dataclass
class EvalResult:
    items: list[dict] = field(default_factory=list)

    @property
    def counts(self) -> Counter:
        return Counter(item["outcome"] for item in self.items)

    def summary(self) -> dict:
        c, total = self.counts, len(self.items)

        def pct(n: int) -> float:
            return round(100 * n / total, 1) if total else 0.0

        return {
            "lines": total,
            "accuracy_pct": pct(c["correct"] + c["asked_correctly"]),
            "wrong_pct": pct(c["wrong"] + c["missed_ask"]),
            "deferred_pct": pct(c["deferred"]),
            "counts": dict(c),
            "by_source": dict(Counter(item["source"] for item in self.items)),
        }


def evaluate(llm: LLM | None, ledgers: Sequence[Ledger], lines: Sequence[StatementLine], bank_ledger: str, *,
             learn: bool = False, client_name: str = "Golden set client", model_only: bool = False) -> EvalResult:
    """learn=True simulates a CA reviewing each line in order: the memory learns the right answer after
    every line, so later lines show how much the teaching helps. model_only=True skips confirmed rules and
    ledger-name matching, so every line is answered by the model (to score a model on its own)."""
    names = {led.name for led in ledgers}
    if bank_ledger not in names:
        raise ValueError(f"bank ledger {bank_ledger!r} isn't in the ledger list")
    result = EvalResult()
    with tempfile.TemporaryDirectory() as tmp:  # a fresh memory for every run
        store = Store(Path(tmp) / "eval.sqlite3")
        company = store.create_company(client_name, client_name, f"{client_name} (Shadow)")
        store.set_ledgers(company.id, list(ledgers))
        memory = Memory(store)
        mapper = LedgerMapper(llm, memory, company.id, client_name, ledgers, bank_ledger,
                              use_rules=not model_only, use_names=not model_only)
        for line in lines:
            expected = (line.expected_ledger or "").strip()
            expects_ask = expected.upper() == ASK_CA
            m = mapper.map_line(line)
            if expects_ask:
                outcome = "asked_correctly" if m.ledger is None else "missed_ask"
            elif m.ledger is None:
                outcome = "deferred"
            else:
                outcome = "correct" if m.ledger == expected else "wrong"
            result.items.append({"line_no": line.line_no, "narration": line.narration, "drcr": line.drcr,
                                 "amount": str(line.amount), "expected": expected, "got": m.ledger,
                                 "source": m.source, "outcome": outcome, "reason": m.reason})
            if learn and not expects_ask and expected in names:
                memory.learn(company.id, line.narration, line.drcr, line.amount, expected, m.ledger, "golden set")
    return result
