"""Build the dashboard's data file for test v2 from the saved results in D:\\ca-ai\\runs\\test-v2.

  python -m ca_ai.bench.tracker --phase "Tuning round 1" --now "..." --waiting "..."

Reads run-*/summary.json, tuning.json (the tuning log Claude keeps) and the answer key, and writes
dashboard/tracker.json with: status, runs, files (latest run), tuning, scope.
"""
from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

RUNS = Path(r"D:\ca-ai\runs\test-v2")
DATA = Path(r"D:\ca-ai\testdata\tally-samples")
IST = timezone(timedelta(hours=5, minutes=30))

# Why each sample file is in or out of the test (by its zip name).
OUT_OF_SCOPE = [
    (("Attendance", "Employee", "Payroll"), "Payroll", "Payroll is outside the MVP (bank statements and accounting into Tally)."),
    (("Stock", "Godown", "Units", "StockJournal"), "Stock and inventory", "Inventory is outside the MVP."),
    (("Sales-Voucher", "Sales-Order", "Sales-order", "POS", "Ledger-Entries-in", "UserDefined"),
     "Sales with items, orders, POS", "Needs stock items in Tally first; comes after the accounting vouchers."),
    (("CostCentre",), "Cost centres", "Needs cost centres switched on in Tally; later."),
    (("Multi-Currency", "multiple-addresses", "multiple-mobile", "primary-Mobile"),
     "Ledger masters, extra fields", "Extra currency and contact fields; after the core ledger fields work."),
]


def ist(iso: str) -> str:
    return datetime.fromisoformat(iso).astimezone(IST).strftime("%Y-%m-%d %H:%M IST")


def scope_rows(key: dict) -> list[dict]:
    manifest = json.loads((DATA / "manifest.json").read_text(encoding="utf-8"))
    in_test = set(key["files"])
    rows = []
    for entry in manifest["files"]:
        xlsx = [c.split("/")[-1] for c in entry["contents"] if c.lower().endswith(".xlsx")]
        name = next((x for x in xlsx if x in in_test), xlsx[0] if xlsx else entry["file"])
        if name in in_test:
            kind = key["files"][name]["kind"]
            rows.append({"download": entry["file"], "file": name,
                         "category": "Vouchers" if kind == "vouchers" else "Ledger masters",
                         "in_test": "Yes", "why": "In the MVP: ledgers and accounting entries."})
            continue
        stem = entry["file"]
        category, why = "Other", "Not in the first round."
        for words, cat, reason in OUT_OF_SCOPE:
            if any(w in stem for w in words):
                category, why = cat, reason
                break
        rows.append({"download": entry["file"], "file": name, "category": category, "in_test": "No", "why": why})
    rows.sort(key=lambda r: (r["in_test"] != "Yes", r["category"], r["file"]))
    return rows


def build(phase: str, now: str, waiting: str) -> dict:
    key = json.loads((DATA / "key" / "expected.json").read_text(encoding="utf-8"))
    runs, latest_files = [], []
    for summary_path in sorted(RUNS.glob("run-*/summary.json")):
        s = json.loads(summary_path.read_text(encoding="utf-8"))
        runs.append({"run": s["run"], "when": ist(s["started_utc"]), "agent": s["agent"], "score_pct": s["score_pct"],
                     "passed": s["passed"], "checks": s["checks"], "blocked_checks": s["blocked_checks"],
                     "decision": s["decision"]})
        latest_files = [{"file": f["file"],
                         "kind": "Vouchers" if key["files"][f["file"]]["kind"] == "vouchers" else "Ledgers",
                         "score_pct": f["score_pct"], "passed": f["passed"], "checks": f["checks"],
                         "records_fully_right": f["records_fully_right"], "records": f["records"],
                         "blocked_checks": f["blocked_checks"], "note": f.get("agent_note", "")}
                        for f in s["files"]]
    # Side by side: when the latest run is the model's (agent v2), each file also shows the latest v1 run's score.
    v1 = None
    for summary_path in sorted(RUNS.glob("run-*/summary.json")):
        s = json.loads(summary_path.read_text(encoding="utf-8"))
        if s.get("agent", "").startswith("v1"):
            v1 = s
    latest = runs[-1]["agent"] if runs else ""
    if v1 and latest.startswith("v2"):
        v1_files = {f["file"]: f for f in v1["files"]}
        for row in latest_files:
            ref = v1_files.get(row["file"])
            if ref:
                row["v1_score_pct"] = ref["score_pct"]
                row["note"] = f"v1 (run {v1['run']}): {ref['score_pct']}% · " + row["note"]
    tuning_path = RUNS / "tuning.json"
    tuning = json.loads(tuning_path.read_text(encoding="utf-8")) if tuning_path.exists() else []
    # How the test, the tuning and the product build work (the dashboard's "How it works" tab): kept by hand.
    workflow_path = RUNS / "workflow.json"
    workflow = json.loads(workflow_path.read_text(encoding="utf-8")) if workflow_path.exists() else {}
    return {
        "status": {"phase": phase, "now": now, "waiting_on_harsh": waiting,
                   "updated": datetime.now(IST).strftime("%Y-%m-%d %H:%M IST")},
        "runs": runs, "files": latest_files, "tuning": tuning, "scope": scope_rows(key),
        "setup": workflow.get("setup", []), "build": workflow.get("build", []),
    }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--phase", required=True)
    ap.add_argument("--now", required=True)
    ap.add_argument("--waiting", default="Nothing right now.")
    args = ap.parse_args(argv)
    data = build(args.phase, args.now, args.waiting)
    out = RUNS / "dashboard" / "tracker.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"wrote {out}: {len(data['runs'])} runs, {len(data['files'])} files, {len(data['tuning'])} tuning rows, "
          f"{len(data['scope'])} scope rows ({sum(r['in_test'] == 'Yes' for r in data['scope'])} in the test)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
