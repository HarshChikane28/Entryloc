"""Compare two test v2 runs file by file, and list what the second one got wrong.

Usage: python -m ca_ai.bench.compare --base 4 --run 5 [--out D:\\ca-ai\\runs\\test-v2\\compare-04-05.md]
"""
from __future__ import annotations

import argparse
import json
import sys
from collections import Counter, defaultdict
from pathlib import Path

RUNS = Path(r"D:\ca-ai\runs\test-v2")


def load(run_no: int) -> tuple[dict, list[dict], list[dict]]:
    d = RUNS / f"run-{run_no:02d}"
    summary = json.loads((d / "summary.json").read_text(encoding="utf-8"))
    checks = [json.loads(line) for line in (d / "checks.jsonl").read_text(encoding="utf-8").splitlines() if line.strip()]
    log = json.loads((d / "agent_log.json").read_text(encoding="utf-8"))
    return summary, checks, log


def compare(base_no: int, run_no: int) -> str:
    base, _, _ = load(base_no)
    run, checks, log = load(run_no)
    base_files = {f["file"]: f for f in base["files"]}
    timing = {e["file"]: e for e in log}
    lines = [f"# Run {run_no} vs run {base_no}", "",
             f"- Run {base_no}: {base['agent']}: **{base['score_pct']}%** ({base['passed']} of {base['checks']})",
             f"- Run {run_no}: {run['agent']}: **{run['score_pct']}%** ({run['passed']} of {run['checks']})", "",
             f"| File | Run {base_no} | Run {run_no} | Records fully right | Model time | Tool calls |",
             "|---|---|---|---|---|---|"]
    for f in run["files"]:
        b = base_files.get(f["file"], {})
        m = timing.get(f["file"], {}).get("model", {})
        lines.append(f"| {f['file']} | {b.get('score_pct', '–')}% | {f['score_pct']}% | "
                     f"{f['records_fully_right']} of {f['records']} | {m.get('seconds', '–')} s | {m.get('tool_calls', '–')} |")
    failed = [c for c in checks if not c.get("blocked") and not c.get("passed")]
    lines += ["", f"## What run {run_no} got wrong ({len(failed)} checks)", ""]
    by_kind = Counter(c["check"].split(":")[0] for c in failed)
    lines += [f"- {kind}: {n}" for kind, n in by_kind.most_common()]
    by_file: dict[str, list[dict]] = defaultdict(list)
    for c in failed:
        by_file[c["file"]].append(c)
    for file, items in by_file.items():
        lines += ["", f"### {file}", "", "| Record | Check | Expected | Got |", "|---|---|---|---|"]
        for c in items[:40]:
            lines.append(f"| {c['record']} | {c['check']} | {str(c.get('expected', ''))[:60]} | {str(c.get('got', ''))[:60]} |")
        if len(items) > 40:
            lines.append(f"| … | {len(items) - 40} more | | |")
    total = sum((e.get("model") or {}).get("seconds", 0) for e in log)
    lines += ["", f"Model time in total: {total / 60:.1f} minutes."]
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", type=int, required=True)
    ap.add_argument("--run", type=int, required=True)
    ap.add_argument("--out")
    args = ap.parse_args(argv)
    text = compare(args.base, args.run)
    out = Path(args.out) if args.out else RUNS / f"compare-{args.base:02d}-{args.run:02d}.md"
    out.write_text(text, encoding="utf-8")
    print(text)
    print(f"saved {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
