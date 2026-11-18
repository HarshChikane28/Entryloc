"""Re-grade saved runs with the current grader and answer key, from the Tally read-back each run saved.

Usage: python -m ca_ai.bench.regrade 1 2 3 4 [--dry-run]
Rewrites summary.json and checks.jsonl; the old summary is kept as summary.before-regrade.json the first time.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from .tally_grade import as_rows, grade, score
from .tally_run import DATA, PASS_MARK, RUNS


def regrade(run_no: int, dry_run: bool = False) -> dict:
    out = RUNS / f"run-{run_no:02d}"
    old = json.loads((out / "summary.json").read_text(encoding="utf-8"))
    key = json.loads((DATA / "key" / "expected.json").read_text(encoding="utf-8"))
    files = old.get("files_in_run") or list(key["files"])
    key = {**key, "files": {n: s for n, s in key["files"].items() if n in files}}
    snapshots = {}
    for name in key["files"]:
        saved = out / "files" / f"{Path(name).stem}.json"
        snapshots[name] = (json.loads(saved.read_text(encoding="utf-8"))["tally_snapshot"] if saved.exists() else {})
    checks = grade(key, snapshots)
    new = score(checks)
    keep = {k: v for k, v in old.items() if k not in new and k != "decision"}
    new.update(keep)
    new["decision"] = ("at or above 70%: repeat up to 3 runs, then fine-tune" if new["score_pct"] >= PASS_MARK
                       else "below 70%: tune the algorithm now, then run again")
    notes = {f["file"]: f.get("agent_note", "") for f in old.get("files", [])}
    for row in new["files"]:
        row["agent_note"] = notes.get(row["file"], "")
    if not dry_run:
        backup = out / "summary.before-regrade.json"
        if not backup.exists():
            backup.write_text(json.dumps(old, indent=2, ensure_ascii=False), encoding="utf-8")
        (out / "summary.json").write_text(json.dumps(new, indent=2, ensure_ascii=False), encoding="utf-8")
        with (out / "checks.jsonl").open("w", encoding="utf-8") as fh:
            for row in as_rows(checks):
                fh.write(json.dumps(row, ensure_ascii=False) + "\n")
    print(f"run {run_no}: {old['score_pct']}% ({old['passed']}/{old['checks']}) → {new['score_pct']}% "
          f"({new['passed']}/{new['checks']}){' [dry run]' if dry_run else ''}")
    return new


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("runs", type=int, nargs="+")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args(argv)
    for n in args.runs:
        regrade(n, args.dry_run)
    return 0


if __name__ == "__main__":
    sys.exit(main())
