#!/usr/bin/env python3
"""Head-to-head model test for the CA AI App. Synthetic data only.

Runs the same tests on each Ollama model and writes logs to runs/<UTC timestamp>/:
  run.log        progress, exactly as printed
  results.jsonl  one record per test item (prompt, settings, raw reply, verdict, timings)
  summary.md     scores ranked accuracy -> calculation -> speed
  summary.json   the same scores as data

Usage (inside the Codespace):
  python3 tests/model_test.py --models ministral-3:8b qwen3.5:9b
"""
from __future__ import annotations

import argparse
import ast
import datetime as dt
import json
import operator
import os
import platform
import re
import time
import urllib.request
from pathlib import Path

OLLAMA = os.environ.get("OLLAMA_URL", "http://127.0.0.1:11434")
HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
CASES = json.loads((HERE / "cases.json").read_text(encoding="utf-8"))

# Sampling settings from each model's official card (checked 2026-11-05).
MODEL_SETTINGS = {
    "qwen3.5": {
        "options": {"temperature": 0.7, "top_p": 0.8, "top_k": 20, "presence_penalty": 1.5},
        "source": "Qwen/Qwen3.5-9B card: non-thinking mode settings",
    },
    "ministral-3": {
        "options": {"temperature": 0.05},
        "source": "mistralai/Ministral-3-8B-Instruct-2512 card: temperature below 0.1 for production; "
                  "its SYSTEM_PROMPT.txt is appended, as in the card's examples",
        "system_prompt_url": "https://huggingface.co/mistralai/Ministral-3-8B-Instruct-2512/resolve/main/SYSTEM_PROMPT.txt",
    },
    "granite4.2": {
        "options": {"temperature": 1.0, "top_p": 0.95},
        "source": "ibm-granite/granite-4.2-8b card: temperature 1.0 required, top_p 0.95",
    },
}
DEFAULT_SETTINGS = {"options": {"temperature": 0.2}, "source": "no official setting recorded; default temperature 0.2"}
COMMON_OPTIONS = {"seed": 42, "num_ctx": 8192}

BASE_SYSTEM = (
    "You are an accounting assistant in an Indian chartered accountant's office. "
    "Follow the instructions exactly. Amounts are in Indian rupees and may use Indian digit "
    "grouping (1,18,000 means one lakh eighteen thousand)."
)

CALC_TOOL = [{
    "type": "function",
    "function": {
        "name": "calculate",
        "description": "Evaluate an arithmetic expression exactly and return the result. "
                       "Use it for every money calculation. Write plain numbers without commas or currency signs.",
        "parameters": {
            "type": "object",
            "properties": {"expression": {"type": "string", "description": "For example: 118000/1.18"}},
            "required": ["expression"],
        },
    },
}]

TOL = 0.005  # amounts must match to the paisa
FIELDS_STR = ["gstin", "invoice_no", "invoice_date"]
FIELDS_NUM = ["taxable_value", "cgst", "sgst", "igst", "total"]


# ---------------------------------------------------------------- helpers

class Log:
    def __init__(self, path: Path):
        self.fh = path.open("a", encoding="utf-8")

    def __call__(self, msg: str) -> None:
        line = f"[{dt.datetime.now(dt.timezone.utc).strftime('%H:%M:%S')}Z] {msg}"
        print(line, flush=True)
        self.fh.write(line + "\n")
        self.fh.flush()


def post(path: str, payload: dict, timeout: int = 1800) -> dict:
    req = urllib.request.Request(OLLAMA + path, data=json.dumps(payload).encode("utf-8"),
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8"))


def get(path: str, timeout: int = 60) -> dict:
    with urllib.request.urlopen(OLLAMA + path, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8"))


def fetch_text(url: str, timeout: int = 60) -> str | None:
    try:
        with urllib.request.urlopen(url, timeout=timeout) as r:
            return r.read().decode("utf-8")
    except Exception:
        return None


def secs(ns) -> float | None:
    return round(ns / 1e9, 3) if isinstance(ns, (int, float)) else None


def mem_gb() -> float | None:
    try:
        for line in Path("/proc/meminfo").read_text().splitlines():
            if line.startswith("MemTotal:"):
                return round(int(line.split()[1]) / 1024 / 1024, 1)
    except Exception:
        pass
    return None


def parse_json(text: str):
    """Returns (parsed, clean). clean is False when JSON had to be dug out of extra text."""
    try:
        return json.loads(text), True
    except Exception:
        m = re.search(r"\{.*\}", text or "", re.S)
        if m:
            try:
                return json.loads(m.group(0)), False
            except Exception:
                pass
    return None, False


def num_equal(a, b) -> bool:
    try:
        return abs(float(a) - float(b)) < TOL
    except (TypeError, ValueError):
        return False


_OPS = {ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul,
        ast.Div: operator.truediv, ast.USub: operator.neg, ast.UAdd: operator.pos}


def safe_eval(expr: str) -> float:
    """Arithmetic only: numbers, + - * / and brackets. Anything else is rejected."""
    cleaned = (expr or "").replace(",", "").replace("₹", "").replace("Rs", "").replace("%", "/100").strip()
    tree = ast.parse(cleaned, mode="eval")

    def ev(node):
        if isinstance(node, ast.Expression):
            return ev(node.body)
        if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)) and not isinstance(node.value, bool):
            return float(node.value)
        if isinstance(node, ast.BinOp) and type(node.op) in _OPS:
            return _OPS[type(node.op)](ev(node.left), ev(node.right))
        if isinstance(node, ast.UnaryOp) and type(node.op) in _OPS:
            return _OPS[type(node.op)](ev(node.operand))
        raise ValueError(f"not allowed in a calculation: {type(node).__name__}")

    return ev(tree)


def numbers_in(text: str) -> list[float]:
    out = []
    for tok in re.findall(r"\d[\d,]*(?:\.\d+)?", text or ""):
        try:
            out.append(float(tok.replace(",", "")))
        except ValueError:
            pass
    return out


# ---------------------------------------------------------------- runner

class Runner:
    def __init__(self, model: str, log: Log, results):
        self.model = model
        self.log = log
        self.results = results
        self.settings = MODEL_SETTINGS.get(model.split(":")[0], DEFAULT_SETTINGS)
        info = post("/api/show", {"model": model, "name": model})
        self.capabilities = info.get("capabilities", [])
        self.details = info.get("details", {})
        self.extra_system = ""
        self.system_prompt_note = "none"
        url = self.settings.get("system_prompt_url")
        if url:
            text = fetch_text(url)
            if text:
                today = dt.date.today()
                text = (text.replace("{name}", model).replace("{today}", today.isoformat())
                        .replace("{yesterday}", (today - dt.timedelta(days=1)).isoformat()))
                self.extra_system = text
                self.system_prompt_note = f"appended {url} ({len(text)} characters)"
            else:
                self.system_prompt_note = f"could not download {url}; ran without it"
        self.calls: list[dict] = []

    def system(self, task: str) -> str:
        s = BASE_SYSTEM + "\n\n" + task
        return s + "\n\n" + self.extra_system if self.extra_system else s

    def loggable(self, messages: list[dict]) -> list[dict]:
        out = []
        for m in messages:
            m = dict(m)
            if m.get("role") == "system" and self.extra_system:
                m["content"] = m["content"].replace(self.extra_system, "<Mistral SYSTEM_PROMPT.txt appended>")
            out.append(m)
        return out

    def chat(self, messages, *, fmt=None, tools=None, num_predict=512, count=True):
        payload = {"model": self.model, "messages": messages, "stream": False,
                   "options": {**COMMON_OPTIONS, **self.settings["options"], "num_predict": num_predict}}
        if "thinking" in self.capabilities:
            payload["think"] = False
        if fmt is not None:
            payload["format"] = fmt
        if tools is not None:
            payload["tools"] = tools
        t0 = time.perf_counter()
        error = None
        try:
            resp = post("/api/chat", payload)
        except Exception as e:  # keep going; the item counts as failed
            resp, error = {}, f"{type(e).__name__}: {e}"
        timing = {
            "wall_s": round(time.perf_counter() - t0, 2),
            "eval_count": resp.get("eval_count"),
            "eval_s": secs(resp.get("eval_duration")),
            "prompt_eval_count": resp.get("prompt_eval_count"),
            "prompt_eval_s": secs(resp.get("prompt_eval_duration")),
            "load_s": secs(resp.get("load_duration")),
            "error": error,
        }
        if count:
            self.calls.append(timing)
        return resp, timing

    def record(self, **rec) -> None:
        self.results.write(json.dumps({"model": self.model, **rec}, ensure_ascii=False) + "\n")
        self.results.flush()


# ---------------------------------------------------------------- tests

def test_mapping(r: Runner) -> dict:
    ledgers = CASES["ledgers"]
    schema = {"type": "object",
              "properties": {"ledger": {"type": "string", "enum": ledgers}, "confidence": {"type": "number"}},
              "required": ["ledger", "confidence"]}
    system = r.system(
        "Task: map one bank statement line to exactly one ledger from the client's ledger list. "
        "Dr means money paid out of the bank account; Cr means money received into it. "
        'Reply only with JSON: {"ledger": "<exact name from the list>", "confidence": <0 to 1>}.\n'
        "Ledger list: " + "; ".join(ledgers))
    correct, t0 = 0, time.perf_counter()
    for case in CASES["mapping"]:
        msgs = [{"role": "system", "content": system},
                {"role": "user", "content": f"Line: {case['narration']} | {case['drcr']} | Rs {case['amount']}"}]
        resp, timing = r.chat(msgs, fmt=schema, num_predict=200)
        content = (resp.get("message") or {}).get("content", "")
        parsed, clean = parse_json(content)
        got = parsed.get("ledger") if isinstance(parsed, dict) else None
        ok = got == case["expected"]
        correct += ok
        r.log(f"  {case['id']:<4} {'PASS' if ok else 'FAIL'}  expected={case['expected']!r} got={got!r}  ({timing['wall_s']}s)")
        r.record(test="mapping", id=case["id"], passed=ok, expected=case["expected"], got=got,
                 clean_json=clean, raw=content, messages=r.loggable(msgs), timing=timing)
    return {"correct": correct, "total": len(CASES["mapping"]), "wall_s": round(time.perf_counter() - t0, 1)}


def test_extraction(r: Runner) -> dict:
    schema = {"type": "object",
              "properties": {**{f: {"type": "string"} for f in FIELDS_STR},
                             **{f: {"type": "number"} for f in FIELDS_NUM}},
              "required": FIELDS_STR + FIELDS_NUM}
    system = r.system(
        "Task: extract fields from a supplier's GST tax invoice. "
        "gstin is the SUPPLIER's GSTIN, not the buyer's. invoice_date must be YYYY-MM-DD. "
        "Amounts are plain numbers without commas or currency signs. Use 0 for a tax that is not charged. "
        "Reply only with JSON.")
    field_ok = field_total = inv_ok = 0
    for inv in CASES["invoices"]:
        msgs = [{"role": "system", "content": system}, {"role": "user", "content": inv["text"]}]
        resp, timing = r.chat(msgs, fmt=schema, num_predict=400)
        content = (resp.get("message") or {}).get("content", "")
        parsed, clean = parse_json(content)
        parsed = parsed if isinstance(parsed, dict) else {}
        per_field = {f: str(parsed.get(f, "")).strip().upper() == str(inv["expected"][f]).upper() for f in FIELDS_STR}
        per_field.update({f: num_equal(parsed.get(f), inv["expected"][f]) for f in FIELDS_NUM})
        n_ok = sum(per_field.values())
        field_ok += n_ok
        field_total += len(per_field)
        all_ok = n_ok == len(per_field)
        inv_ok += all_ok
        wrong = [f for f, v in per_field.items() if not v]
        r.log(f"  {inv['id']:<4} {'PASS' if all_ok else 'FAIL'}  {n_ok}/{len(per_field)} fields"
              + (f"  wrong: {wrong}" if wrong else "") + f"  ({timing['wall_s']}s)")
        r.record(test="extraction", id=inv["id"], passed=all_ok, fields=per_field, expected=inv["expected"],
                 got=parsed, clean_json=clean, raw=content, messages=r.loggable(msgs), timing=timing)
    return {"fields_correct": field_ok, "fields_total": field_total,
            "invoices_correct": inv_ok, "invoices_total": len(CASES["invoices"])}


def test_calc(r: Runner) -> dict:
    correct = 0
    for c in CASES["calculations"]:
        schema = {"type": "object", "properties": {k: {"type": "number"} for k in c["keys"]}, "required": c["keys"]}
        system = r.system("Task: do the arithmetic yourself, without tools. Reply only with JSON numbers "
                          "(no commas, no currency signs) using these keys: " + ", ".join(c["keys"]) + ".")
        msgs = [{"role": "system", "content": system}, {"role": "user", "content": c["question"]}]
        resp, timing = r.chat(msgs, fmt=schema, num_predict=300)
        content = (resp.get("message") or {}).get("content", "")
        parsed, clean = parse_json(content)
        parsed = parsed if isinstance(parsed, dict) else {}
        ok = all(num_equal(parsed.get(k), v) for k, v in c["expected"].items())
        correct += ok
        r.log(f"  {c['id']:<4} {'PASS' if ok else 'FAIL'}  expected={c['expected']} got={parsed}  ({timing['wall_s']}s)")
        r.record(test="calculation", id=c["id"], passed=ok, expected=c["expected"], got=parsed,
                 clean_json=clean, raw=content, messages=r.loggable(msgs), timing=timing)
    return {"correct": correct, "total": len(CASES["calculations"])}


def test_tools(r: Runner) -> dict:
    by_id = {c["id"]: c for c in CASES["calculations"]}
    system = r.system("Task: you have a calculate tool. Use it for every calculation, then give the final answer "
                      "in one short sentence that states the amounts.")
    passed = 0
    for qid in CASES["tool_questions"]:
        c = by_id[qid]
        msgs = [{"role": "system", "content": system}, {"role": "user", "content": c["question"]}]
        calls_log, final, timings, rounds = [], "", [], 0
        for rounds in range(1, 5):
            resp, timing = r.chat(msgs, tools=CALC_TOOL, num_predict=400)
            timings.append(timing)
            msg = resp.get("message") or {}
            tool_calls = msg.get("tool_calls") or []
            if not tool_calls:
                final = msg.get("content", "")
                break
            msgs.append({"role": "assistant", "content": msg.get("content", ""), "tool_calls": tool_calls})
            for tc in tool_calls:
                fn = tc.get("function") or {}
                args = fn.get("arguments", {})
                if isinstance(args, str):
                    try:
                        args = json.loads(args)
                    except Exception:
                        args = {"expression": args}
                expr = args.get("expression") if isinstance(args, dict) else None
                try:
                    result = f"{safe_eval(expr):.2f}"
                except Exception as e:
                    result = f"error: {e}"
                calls_log.append({"name": fn.get("name"), "expression": expr, "result": result})
                msgs.append({"role": "tool", "content": result, "tool_name": fn.get("name") or "calculate"})
        used_tool = any(cl["name"] == "calculate" and not cl["result"].startswith("error") for cl in calls_log)
        found = numbers_in(final)
        answer_ok = all(any(abs(n - float(v)) < TOL for n in found) for v in c["expected"].values())
        ok = used_tool and answer_ok
        passed += ok
        r.log(f"  T-{qid:<3} {'PASS' if ok else 'FAIL'}  tool_calls={len(calls_log)} answer_ok={answer_ok}  "
              f"({sum(t['wall_s'] for t in timings):.1f}s)")
        r.record(test="tool_calling", id=f"T-{qid}", passed=ok, used_tool=used_tool, answer_ok=answer_ok,
                 tool_calls=calls_log, final=final, expected=c["expected"], rounds=rounds,
                 messages=r.loggable(msgs), timings=timings)
    return {"correct": passed, "total": len(CASES["tool_questions"])}


# ---------------------------------------------------------------- main

def write_summary(out: Path, env: dict, summaries: list[dict]) -> str:
    ranked = sorted(summaries, key=lambda s: (-s["accuracy_pct"], -s["calculation_pct"], -(s["gen_tokens_per_s"] or 0)))
    (out / "summary.json").write_text(json.dumps({"environment": env, "ranked": ranked}, indent=2, ensure_ascii=False),
                                      encoding="utf-8")
    lines = [
        f"# Model test: {' vs '.join(s['model'] for s in summaries)}",
        "",
        f"Run started {env['started_utc']} (UTC). Synthetic data only. Ranked by accuracy, then calculation, "
        "then speed. Rule (Harsh, 2026-11-05): best score wins.",
        "",
        "## Ranking",
        "| Rank | Model | Accuracy | Calculation | Speed (tokens/s) | Total time |",
        "|---|---|---|---|---|---|",
    ]
    for i, s in enumerate(ranked, 1):
        lines.append(f"| {i} | `{s['model']}` | {s['accuracy_pct']}% | {s['calculation_pct']}% | "
                     f"{s['gen_tokens_per_s']} | {s['total_wall_s']} s |")
    lines += ["", f"**Winner by the rule: `{ranked[0]['model']}`**", "", "## Detail",
              "| Model | Mapping | Extraction fields | Invoices fully right | Arithmetic, no tools | Tool test | "
              "Prompt tokens/s | Errors |",
              "|---|---|---|---|---|---|---|---|"]
    for s in ranked:
        m, e, c, t = s["mapping"], s["extraction"], s["calculation"], s["tool_calling"]
        lines.append(f"| `{s['model']}` | {m['correct']}/{m['total']} | {e['fields_correct']}/{e['fields_total']} | "
                     f"{e['invoices_correct']}/{e['invoices_total']} | {c['correct']}/{c['total']} | "
                     f"{t['correct']}/{t['total']} | {s['prompt_tokens_per_s']} | {len(s['errors'])} |")
    lines += ["", "## How the scores are made",
              "- Accuracy = average of ledger mapping % and invoice-field %.",
              "- Calculation = average of arithmetic-without-tools % and tool-test %.",
              "- Speed = generated tokens per second (CPU only). Total time = all test calls after the warm-up.",
              "", "## Setup",
              f"- Environment: {json.dumps(env, ensure_ascii=False)}"]
    for s in ranked:
        lines.append(f"- `{s['model']}`: size {s['size_gb']} GB, {s['parameter_size']}, {s['quantization']}, "
                     f"capabilities {s['capabilities']}, think={s['think']}, settings {s['settings']} "
                     f"({s['settings_source']}); system prompt: {s['system_prompt']}; digest {s['digest']}")
    lines += ["", "## Caveats",
              "- One run per item (seed 42) on a small synthetic set: a first signal, not a final verdict.",
              "- Speed is CPU-only on a 4-core Codespace; the laptop and an office box will differ.",
              "- Each model uses its own official sampling settings, so the comparison is \"as the maker recommends\"."]
    text = "\n".join(lines) + "\n"
    (out / "summary.md").write_text(text, encoding="utf-8")
    return text


def main() -> None:
    ap = argparse.ArgumentParser(description="Head-to-head model test (synthetic data only)")
    ap.add_argument("--models", nargs="+", required=True)
    ap.add_argument("--out", default=str(ROOT / "runs"))
    args = ap.parse_args()

    stamp = dt.datetime.now(dt.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    out = Path(args.out) / stamp
    out.mkdir(parents=True, exist_ok=True)
    log = Log(out / "run.log")
    results = (out / "results.jsonl").open("w", encoding="utf-8")
    env = {"started_utc": stamp, "ollama_version": get("/api/version").get("version"),
           "cpus": os.cpu_count(), "mem_total_gb": mem_gb(), "python": platform.python_version(),
           "platform": platform.platform()}
    log(f"Environment: {json.dumps(env)}")
    tags = {m.get("name"): m for m in get("/api/tags").get("models", [])}

    summaries = []
    for model in args.models:
        log(f"=== {model} ===")
        r = Runner(model, log, results)
        tag = tags.get(model, {})
        info = {"model": model, "digest": tag.get("digest"), "size_gb": round((tag.get("size") or 0) / 1e9, 2),
                "parameter_size": r.details.get("parameter_size"), "quantization": r.details.get("quantization_level"),
                "capabilities": r.capabilities, "settings": {**COMMON_OPTIONS, **r.settings["options"]},
                "settings_source": r.settings["source"], "system_prompt": r.system_prompt_note,
                "think": False if "thinking" in r.capabilities else "not applicable"}
        log(f"Model info: {json.dumps(info, ensure_ascii=False)}")
        _, warm = r.chat([{"role": "user", "content": "Reply with the single word OK."}], num_predict=10, count=False)
        log(f"Warm-up (model load) took {warm['wall_s']}s")

        t_model = time.perf_counter()
        log("Accuracy 1: ledger mapping (10 lines)")
        mapping = test_mapping(r)
        log("Accuracy 2: invoice extraction (3 invoices, 8 fields each)")
        extraction = test_extraction(r)
        log("Calculation 1: arithmetic without tools (4 questions)")
        calc = test_calc(r)
        log("Calculation 2: tool calling with a calculator (3 questions)")
        tools = test_tools(r)
        total_wall = time.perf_counter() - t_model

        ev_n = sum(c["eval_count"] or 0 for c in r.calls)
        ev_s = sum(c["eval_s"] or 0 for c in r.calls)
        pe_n = sum(c["prompt_eval_count"] or 0 for c in r.calls)
        pe_s = sum(c["prompt_eval_s"] or 0 for c in r.calls)
        mapping_pct = 100 * mapping["correct"] / mapping["total"]
        extraction_pct = 100 * extraction["fields_correct"] / extraction["fields_total"]
        calc_pct = 100 * calc["correct"] / calc["total"]
        tools_pct = 100 * tools["correct"] / tools["total"]
        s = {**info, "mapping": mapping, "extraction": extraction, "calculation": calc, "tool_calling": tools,
             "accuracy_pct": round((mapping_pct + extraction_pct) / 2, 1),
             "calculation_pct": round((calc_pct + tools_pct) / 2, 1),
             "gen_tokens_per_s": round(ev_n / ev_s, 2) if ev_s else None,
             "prompt_tokens_per_s": round(pe_n / pe_s, 2) if pe_s else None,
             "total_wall_s": round(total_wall, 1), "calls": len(r.calls),
             "errors": [c["error"] for c in r.calls if c["error"]]}
        summaries.append(s)
        log(f"Scores for {model}: accuracy {s['accuracy_pct']}%, calculation {s['calculation_pct']}%, "
            f"speed {s['gen_tokens_per_s']} tokens/s, total {s['total_wall_s']}s, errors {len(s['errors'])}")
        try:
            post("/api/generate", {"model": model, "keep_alive": 0}, timeout=120)  # free the RAM for the next model
        except Exception:
            pass

    results.close()
    log("Summary:\n" + write_summary(out, env, summaries))
    log(f"Logs written to {out}")


if __name__ == "__main__":
    main()
