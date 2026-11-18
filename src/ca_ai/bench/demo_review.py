"""Measure how much CA work is left after mapping, with the 2026-11-17 mapping fixes (learn within the statement,
customer/supplier from the money's direction, cleaned proposed names). Compare with demo_mapping run 1 (run A).

Same statement (168 lines from Tally's demo company) and the same client ledger list as run A (read from run A's own
store, so nothing differs but the code). Nothing is posted to Tally.

1. The product maps every line with the real model (rules first, then the model).
2. A stand-in CA (this script, labelled "CA stand-in (test)") goes through the lines IN ORDER, re-reading each line just
   before deciding it, so lines already settled by a rule the CA taught a moment earlier are counted as such:
   - right on the model's or a rule's ledger → the CA only confirms (the product shows it as done);
   - wrong or left empty → the CA decides it (a correction): an existing ledger, a proposal, or a new ledger.
3. Proposals: approved with the demo's group (a group fix counts as CA work) or rejected.

Usage: python -m ca_ai.bench.demo_review --run N
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from collections import Counter
from pathlib import Path

KEY = Path(r"D:\ca-ai\testdata\tally-demo\statement")
RUN_A = Path(r"D:\ca-ai\runs\demo-statement\run-01")
RUNS = Path(r"D:\ca-ai\runs\demo-review")
CA = "CA stand-in (test)"


def norm(text) -> str:
    return " ".join(str(text or "").split()).casefold()


def main(argv: list[str] | None = None) -> int:
    from ..audit import AuditLog
    from ..config import Settings
    from ..llm import OllamaLLM
    from ..service import Service
    from ..store import Store
    from .tally_run import keep_awake

    ap = argparse.ArgumentParser()
    ap.add_argument("--run", type=int, required=True)
    ap.add_argument("--bank", default="HDFC Bank")
    ap.add_argument("--model", default="ministral-3:8b")
    ap.add_argument("--limit", type=int, default=0, help="first N lines only (a quick check)")
    args = ap.parse_args(argv)
    keep_awake()
    out = RUNS / f"run-{args.run:02d}"
    if (out / "summary.json").exists():
        raise SystemExit(f"{out} already has results")
    out.mkdir(parents=True, exist_ok=True)
    key = json.loads((KEY / "key.json").read_text(encoding="utf-8"))["lines"]
    csv_bytes = (KEY / "statement.csv").read_bytes()
    if args.limit:
        rows = csv_bytes.decode("utf-8").splitlines(keepends=True)
        csv_bytes, key = "".join(rows[:args.limit + 1]).encode("utf-8"), key[:args.limit]
    ledgers = Store(RUN_A / "data" / "ca_ai.sqlite3").get_ledgers(1)  # run A's client list (CA AI LAB)
    settings = Settings(data_dir=out / "data")
    svc = Service(settings, Store(settings.db_path), AuditLog(settings.audit_path),
                  OllamaLLM(settings.ollama_url, args.model, timeout=900, seed=42), None)
    cid = svc.create_company("Demo statement review")["id"]
    svc.set_ledgers(cid, ledgers, "run A's ledger list (CA AI LAB)")
    bid = svc.create_batch(cid, "statement.csv", csv_bytes, bank_ledger=args.bank)["id"]
    print(f"{len(ledgers)} ledgers; {len(key)} lines; mapping with {args.model}…", flush=True)
    t0 = time.perf_counter()
    view = svc.map_batch(bid)
    seconds = round(time.perf_counter() - t0, 1)

    # ---- 1. the model's mapping, before any CA work (same grading as run A)
    proposals = {nl["name"]: nl for nl in svc.new_ledgers(cid)}
    model = [{"line_no": ln["line_no"], "narration": ln["narration"], "drcr": ln["drcr"], "expected": w["ledger"],
              "expected_group": w["group"], "got": ln["ledger"], "source": ln["source"], "reason": ln["reason"],
              "ledger_ok": norm(ln["ledger"]) == norm(w["ledger"])} for ln, w in zip(view["lines"], key)]
    distinct = {}
    for nl in proposals.values():
        want = next((w["group"] for w in key if norm(w["ledger"]) == norm(nl["name"])), None)
        distinct[nl["name"]] = {"group": nl["group"], "expected_group": want,
                                "group_ok": want is not None and norm(want) == norm(nl["group"])}
    print(f"model: {sum(m['ledger_ok'] for m in model)} of {len(model)} right ({seconds} s)", flush=True)

    # ---- 2. the stand-in CA, in order
    work = Counter()
    known = {norm(led.name) for led in ledgers}
    trail = []
    for m, want in zip(model, key):
        line = next(ln for ln in svc.batch_view(bid)["lines"] if ln["line_no"] == m["line_no"])
        if line.get("reviewed_by"):
            continue
        by_rule = line["source"] == "rule" and line["reason"].startswith("same pattern as line")
        if norm(line["ledger"]) == norm(want["ledger"]):
            work["settled_by_rule" if by_rule else "confirmed"] += 1
            if not by_rule:
                svc.review_line(bid, m["line_no"], line["ledger"], CA)
            trail.append({"line_no": m["line_no"], "ca": "rule" if by_rule else "confirm"})
            continue
        work["rule_wrong" if by_rule else ("asked" if line["ledger"] is None else "model_wrong")] += 1
        open_new = {norm(nl["name"]): nl for nl in svc.new_ledgers(cid) if nl["status"] in ("proposed", "approved")}
        if norm(want["ledger"]) in known or norm(want["ledger"]) in open_new:
            name = (open_new.get(norm(want["ledger"])) or {}).get("name") or next(
                led.name for led in ledgers if norm(led.name) == norm(want["ledger"]))
            r = svc.review_line(bid, m["line_no"], name, CA, "corrected to the demo's ledger")
        else:
            r = svc.line_new_ledger(bid, m["line_no"], want["ledger"], want["group"], {}, CA, "the demo's ledger")
            work["ledger_created_by_ca"] += 1
        trail.append({"line_no": m["line_no"], "ca": "decided", "also_mapped": r.get("also_mapped", [])})
    for nl in svc.new_ledgers(cid, "proposed"):
        want_group = next((w["group"] for w in key if norm(w["ledger"]) == norm(nl["name"])), None)
        if want_group is None:
            svc.reject_new_ledger(nl["id"], CA, "not a ledger the demo uses")
            work["proposal_rejected"] += 1
        else:
            if norm(want_group) != norm(nl["group"]):
                work["proposal_group_fixed"] += 1
            svc.approve_new_ledger(nl["id"], CA, group=want_group)
    decided = work["asked"] + work["model_wrong"] + work["rule_wrong"]

    final = svc.batch_view(bid)["lines"]
    summary = {
        "run": args.run, "model": args.model, "lines": len(key), "seconds": seconds,
        "seconds_per_line": round(seconds / len(key), 1) if key else None,
        "model_right": sum(m["ledger_ok"] for m in model),
        "model_asked_ca": sum(m["got"] is None for m in model),
        "model_wrong_ledger": sum(bool(m["got"]) and not m["ledger_ok"] for m in model),
        "new_ledgers_proposed": len(distinct),
        "new_ledgers_matching_demo": sum(d["expected_group"] is not None for d in distinct.values()),
        "new_ledger_groups_right": sum(d["group_ok"] for d in distinct.values()),
        "ca_lines_decided": decided, "ca_work": dict(work),
        "final_lines_right": sum(norm(ln["ledger"]) == norm(w["ledger"]) for ln, w in zip(final, key)),
        "compare_run_a": json.loads((RUN_A / "summary.json").read_text(encoding="utf-8")),
        "new_ledgers": distinct,
    }
    summary["compare_run_a"] = {k: summary["compare_run_a"].get(k) for k in (
        "ledger_right", "asked_ca", "new_ledgers_proposed", "new_ledgers_matching_demo", "new_ledger_groups_right",
        "seconds_per_line")}
    (out / "model_lines.jsonl").write_text("\n".join(json.dumps(m, ensure_ascii=False) for m in model) + "\n",
                                           encoding="utf-8")
    (out / "ca_trail.jsonl").write_text("\n".join(json.dumps(t) for t in trail) + "\n", encoding="utf-8")
    (out / "summary.json").write_text(json.dumps(summary, indent=2, ensure_ascii=False), encoding="utf-8")
    print(json.dumps({k: v for k, v in summary.items() if k != "new_ledgers"}, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
