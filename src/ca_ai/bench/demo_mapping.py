"""Map the demo statement with the product's own flow and the real model, then grade it against the demo's answers.

The product reads the statement (built by demo_statement.py from Tally's demo company), the model maps each line to a
ledger from the client's list or proposes a new ledger (name taken from the line, group from Tally's), and code grades:
- ledger: the line's ledger (existing or proposed) equals the ledger the demo's bookkeeper used;
- group: a proposed ledger's group equals that ledger's group in the demo;
- asked the CA: lines the model left for the CA.
Nothing is posted to Tally. The client's ledger list is read from the real-books company, as the product does.

Usage: python -m ca_ai.bench.demo_mapping --run N [--tally "CA AI LAB"] [--copy "CA_AI_Test"] [--bank "HDFC Bank"]
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from collections import Counter
from pathlib import Path

KEY = Path(r"D:\ca-ai\testdata\tally-demo\statement")
RUNS = Path(r"D:\ca-ai\runs\demo-statement")


def norm(text) -> str:
    return " ".join(str(text or "").split()).casefold()


def main(argv: list[str] | None = None) -> int:
    from ..audit import AuditLog
    from ..config import Settings
    from ..llm import OllamaLLM
    from ..service import Service
    from ..store import Store
    from ..tally import TallyClient
    from .tally_run import keep_awake

    ap = argparse.ArgumentParser()
    ap.add_argument("--run", type=int, required=True)
    ap.add_argument("--tally", default="CA AI LAB")
    ap.add_argument("--copy", default="CA_AI_Test")
    ap.add_argument("--bank", default="HDFC Bank")
    ap.add_argument("--model", default="ministral-3:8b")
    args = ap.parse_args(argv)
    keep_awake()
    out = RUNS / f"run-{args.run:02d}"
    if (out / "summary.json").exists():
        raise SystemExit(f"{out} already has results")
    out.mkdir(parents=True, exist_ok=True)
    key = json.loads((KEY / "key.json").read_text(encoding="utf-8"))
    settings = Settings(data_dir=out / "data")
    llm = OllamaLLM(settings.ollama_url, args.model, timeout=900, seed=42)
    svc = Service(settings, Store(settings.db_path), AuditLog(settings.audit_path), llm,
                  TallyClient("http://127.0.0.1:9000", timeout=60))
    cid = svc.create_company("Demo statement check", tally_company=args.tally, shadow_company=args.copy)["id"]
    synced = svc.sync_ledgers_from_tally(cid)["count"]
    batch = svc.create_batch(cid, "statement.csv", (KEY / "statement.csv").read_bytes(), bank_ledger=args.bank)
    print(f"{synced} ledgers from {args.tally!r}; {batch['summary']['lines']} lines; mapping with {args.model}…", flush=True)
    t0 = time.perf_counter()
    view = svc.map_batch(batch["id"])
    seconds = round(time.perf_counter() - t0, 1)
    new = {nl["name"]: nl for nl in svc.new_ledgers(cid)}
    rows = []
    for ln, want in zip(view["lines"], key["lines"]):
        got = ln["ledger"]
        proposal = new.get(got or "")
        row = {"line_no": ln["line_no"], "date": ln["date"], "narration": ln["narration"], "drcr": ln["drcr"],
               "amount": ln["amount"], "expected_ledger": want["ledger"], "expected_group": want["group"],
               "got_ledger": got, "source": ln["source"], "reason": ln["reason"],
               "new_ledger": bool(proposal), "got_group": proposal["group"] if proposal else None,
               "ledger_ok": norm(got) == norm(want["ledger"]),
               "group_ok": (norm(proposal["group"]) == norm(want["group"])) if proposal else None}
        rows.append(row)
    n = len(rows)
    proposals = [r for r in rows if r["new_ledger"]]
    distinct = {}
    for nl in new.values():
        expected = next((r["expected_group"] for r in rows if norm(r["expected_ledger"]) == norm(nl["name"])), None)
        distinct[nl["name"]] = {"group": nl["group"], "expected_group": expected,
                                "matches_a_demo_ledger": expected is not None,
                                "group_ok": expected is not None and norm(expected) == norm(nl["group"])}
    summary = {
        "run": args.run, "model": args.model, "lines": n, "seconds": seconds,
        "seconds_per_line": round(seconds / n, 1) if n else None,
        "ledger_right": sum(r["ledger_ok"] for r in rows),
        "ledger_right_pct": round(100 * sum(r["ledger_ok"] for r in rows) / n, 1) if n else None,
        "asked_ca": sum(r["got_ledger"] is None for r in rows),
        "booked_to_an_existing_ledger": sum(bool(r["got_ledger"]) and not r["new_ledger"] for r in rows),
        "lines_on_new_ledgers": len(proposals),
        "new_ledgers_proposed": len(distinct),
        "new_ledgers_matching_demo": sum(d["matches_a_demo_ledger"] for d in distinct.values()),
        "new_ledger_groups_right": sum(d["group_ok"] for d in distinct.values()),
        "by_source": dict(Counter(r["source"] for r in rows)),
        "wrong_examples": [r for r in rows if not r["ledger_ok"]][:15],
        "new_ledgers": distinct,
    }
    (out / "lines.jsonl").write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in rows) + "\n", encoding="utf-8")
    (out / "summary.json").write_text(json.dumps(summary, indent=2, ensure_ascii=False), encoding="utf-8")
    print(json.dumps({k: v for k, v in summary.items() if k not in ("wrong_examples", "new_ledgers")}, indent=1))
    print(f"saved {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
