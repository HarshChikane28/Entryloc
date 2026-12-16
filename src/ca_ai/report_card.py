"""A report card for a model: can Entryloc use it, and how well does it map bank statements?

    python -m ca_ai report-card --data <golden folder> --provider openai --url http://127.0.0.1:8080/v1 --model my-model

1. The compatibility check (model_check.py): plain answers, structured JSON for mapping, tool calls.
2. The golden-set score (evaluate.py): every line of the golden set goes through the product's own mapper
   (rules, name matching, then the model), and each answer is compared with the correct ledger.
3. Speed: seconds per line the model had to answer.

Everything is written to one folder: report_card.md (for people), summary.json (to compare later with
--compare), lines.jsonl (every line's answer) and check.json.
"""
from __future__ import annotations

import json
import re
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Sequence

from .evaluate import evaluate
from .ledgers import Ledger
from .model_check import check_model, check_summary
from .statements import StatementLine


def _slug(text: str) -> str:
    return re.sub(r"[^A-Za-z0-9._-]+", "-", text).strip("-")[:60] or "model"


def run_report_card(llm, ledgers: Sequence[Ledger], lines: Sequence[StatementLine], bank_ledger: str, out_root: Path,
                    *, data_label: str = "", learn: bool = False, skip_check: bool = False,
                    model_only: bool = True) -> tuple[Path, dict]:
    """model_only (the default) sends every line to the model; False scores the whole product flow
    (confirmed rules and ledger-name matching first, the model for the rest)."""
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    out = Path(out_root) / f"report-card-{_slug(getattr(llm, 'model', 'model'))}-{stamp}"
    out.mkdir(parents=True, exist_ok=True)

    check = {"skipped": True} if skip_check else check_summary(llm, check_model(llm))
    (out / "check.json").write_text(json.dumps(check, indent=2, ensure_ascii=False), encoding="utf-8")

    t0 = time.perf_counter()
    result = evaluate(llm, ledgers, lines, bank_ledger, learn=learn, model_only=model_only)
    seconds = round(time.perf_counter() - t0, 1)
    with (out / "lines.jsonl").open("w", encoding="utf-8") as fh:
        for item in result.items:
            fh.write(json.dumps(item, ensure_ascii=False) + "\n")
    scores = result.summary()
    by_model = scores["by_source"].get("model", 0)
    summary = {
        "model": getattr(llm, "model", None), "provider": getattr(llm, "provider", None),
        "url": getattr(llm, "base_url", None), "data": data_label, "learn": learn, "created_utc": stamp,
        "scored": "model only" if model_only else "product flow (rules and name matching first)",
        "compatible": None if skip_check else check["ok"], **scores,
        "seconds_total": seconds, "seconds_per_model_line": round(seconds / by_model, 1) if by_model else None,
    }
    (out / "summary.json").write_text(json.dumps(summary, indent=2, ensure_ascii=False), encoding="utf-8")
    return out, {"summary": summary, "check": check}


def _cell(summary: dict, key: str) -> str:
    value = summary.get(key)
    if value is None:
        return "n/a"
    if key.endswith("_pct"):
        return f"{value}%"
    return str(value)


def render_markdown(summary: dict, check: dict, baseline: dict | None = None) -> str:
    rows = [("Lines scored", "lines"), ("Right (incl. correctly asked the CA)", "accuracy_pct"),
            ("Wrong (would be posted wrongly without review)", "wrong_pct"),
            ("Left for the CA although the answer was clear", "deferred_pct"),
            ("Seconds per line the model answered", "seconds_per_model_line"), ("Total seconds", "seconds_total")]
    title = f"# Model report card: {summary['model']}"
    out = [title, "",
           f"- Provider: {summary.get('provider')} at {summary.get('url')}",
           f"- Golden set: {summary.get('data') or '(not named)'}; learning between lines: {'on' if summary.get('learn') else 'off'}",
           f"- Scored: {summary.get('scored', 'model only')}",
           f"- Made: {summary.get('created_utc')} (UTC)", ""]
    out += ["## 1. Can Entryloc use it?", ""]
    if check.get("skipped"):
        out += ["Skipped (--skip-check).", ""]
    else:
        out += [f"**{'Yes' if check.get('ok') else 'Not fully'}.**", "", "| Check | Result | Seconds | Detail |",
                "|---|---|---|---|"]
        for c in check.get("checks", []):
            out.append(f"| {c['name']} | {'pass' if c['ok'] else 'FAIL'} | {c['seconds']} | {c['detail']} |")
        if len(check.get("checks", [])) < 3:
            out.append("| (rest) | not run | n/a | the server didn't answer, so the other checks were skipped |")
        out.append("")
    out += ["## 2. Bank statement mapping", ""]
    if baseline:
        out += [f"| | {summary['model']} | {baseline.get('model')} (baseline) |", "|---|---|---|"]
        out += [f"| {label} | {_cell(summary, key)} | {_cell(baseline, key)} |" for label, key in rows]
    else:
        out += [f"| | {summary['model']} |", "|---|---|"]
        out += [f"| {label} | {_cell(summary, key)} |" for label, key in rows]
    out += ["", f"Answers by source: {json.dumps(summary.get('by_source', {}))}. "
            "Only \"model\" lines test the model (rules and name matches don't use it).",
            "", "Wrong answers are the dangerous ones: they look finished. Every line still goes through the CA's "
            "review and the copy company before the real books.", ""]
    return "\n".join(out)
