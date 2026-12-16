"""Compatibility check for a model: can the engine use it?

Three short checks, each through the same code paths the product uses:
  answers   the server answers a plain chat message;
  mapping   the ledger mapper gets a valid JSON answer (structured output) for one statement line;
  tools     the model calls a tool when asked to (the tool-using agent needs this).

The line, ledgers and tool here are a tiny made-up example (synthetic, not client data); they only test that the
model and server work with Entryloc. How *well* a model maps real statements is measured by `python -m ca_ai
report-card` on a golden set.
"""
from __future__ import annotations

import time
from dataclasses import asdict, dataclass
from decimal import Decimal
from datetime import date

from .ledgers import Ledger
from .llm import LLMError
from .mapping import ASK_CA, LedgerMapper, build_user_prompt, parse_json_object
from .statements import StatementLine

# Synthetic example, labelled as such: made-up ledgers and one made-up statement line.
CHECK_LEDGERS = [
    Ledger("Example Bank", "Bank Accounts"),
    Ledger("Rent", "Indirect Expenses"),
    Ledger("Electricity Charges", "Indirect Expenses"),
    Ledger("Salaries", "Indirect Expenses"),
]
CHECK_LINE = StatementLine(line_no=1, date=date(2026, 4, 1), narration="UPI-STATE POWER CO-ELECTRICITY BILL APR",
                           debit=Decimal("4320.00"))
CHECK_TOOL = {"type": "function", "function": {
    "name": "get_ledger_balance",
    "description": "Return the closing balance of one ledger in the books.",
    "parameters": {"type": "object", "properties": {"ledger": {"type": "string", "description": "the ledger's name"}},
                   "required": ["ledger"]}}}


@dataclass
class CheckResult:
    name: str
    ok: bool
    seconds: float
    detail: str


def _timed(fn) -> tuple[bool, str, float]:
    t0 = time.perf_counter()
    try:
        ok, detail = fn()
    except LLMError as e:
        ok, detail = False, str(e)
    except Exception as e:  # a server that answers something unexpected must not crash the check
        ok, detail = False, f"{type(e).__name__}: {e}"
    return ok, detail, round(time.perf_counter() - t0, 1)


def check_model(llm) -> list[CheckResult]:
    results: list[CheckResult] = []

    def answers():
        reply = llm.chat([{"role": "user", "content": "Reply with the single word: ready"}], max_tokens=20)
        text = reply.content.strip()
        return (bool(text), f"answered {text[:60]!r}" if text else "the reply was empty")

    def mapping():
        class _NoMemory:  # the check must not read or teach the real memory
            def rule_for(self, *a): return None
            def similar_examples(self, *a): return []

        mapper = LedgerMapper(llm, _NoMemory(), 0, "Example client (synthetic)", CHECK_LEDGERS, "Example Bank")
        reply = llm.chat([{"role": "system", "content": mapper.system},
                          {"role": "user", "content": build_user_prompt(CHECK_LINE, [])}],
                         schema=mapper.schema, max_tokens=200)
        answer = parse_json_object(reply.content)
        ledger = str(answer.get("ledger", "")).strip()
        allowed = [*mapper.allowed, ASK_CA]
        if not answer:
            return False, f"no JSON object in the reply: {reply.content[:120]!r}"
        if ledger not in allowed:
            return False, f"answered {ledger!r}, which isn't one of the choices"
        right = "the expected ledger" if ledger == "Electricity Charges" else "a valid choice, but not the expected one"
        return True, f"valid JSON, picked {ledger!r} ({right})"

    def tools():
        reply = llm.chat([{"role": "system", "content": "You answer questions about the books by calling tools."},
                          {"role": "user", "content": "What is the closing balance of the ledger Rent? Use the tool."}],
                         tools=[CHECK_TOOL], max_tokens=200)
        calls = [c.get("function") or {} for c in reply.tool_calls]
        if not calls:
            return False, "no tool call; the model answered in text instead (the tool-using agent won't work)"
        fn = calls[0]
        args = fn.get("arguments")
        if fn.get("name") != "get_ledger_balance":
            return False, f"called an unknown tool {fn.get('name')!r}"
        if not isinstance(args, dict) or "ledger" not in args:
            return False, f"called the tool with arguments that aren't valid: {args!r}"
        return True, f"called get_ledger_balance({args['ledger']!r})"

    for name, fn in (("answers", answers), ("mapping", mapping), ("tools", tools)):
        ok, detail, seconds = _timed(fn)
        results.append(CheckResult(name, ok, seconds, detail))
        if name == "answers" and not ok:  # the server isn't usable; the other checks would only repeat the error
            break
    return results


def check_summary(llm, results: list[CheckResult]) -> dict:
    return {"provider": getattr(llm, "provider", None), "url": getattr(llm, "base_url", None),
            "model": getattr(llm, "model", None), "ok": bool(results) and all(r.ok for r in results)
            and len(results) == 3, "checks": [asdict(r) for r in results]}
