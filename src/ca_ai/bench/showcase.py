"""Import Tally's sample files into the test company and LEAVE them there, so Harsh can see them in TallyPrime.

The graded runs (tally_run.py) empty the company after every file, by design, so each file is scored on its own;
that is why nothing from runs 2-7 stays visible. This command does one cumulative import instead:
1. empty the company once;
2. ledger files first (they describe ledgers fully), then voucher files (they only add ledgers that are missing);
3. read the company back and check every record from the files is there (same grader, extra-entry checks off,
   since other files' records are expected to be present too);
4. leave everything in place.

"Ledger amount in two columns" lists the same 4 vouchers as "Amount in Same Column" (twin files), so it is left out
to avoid posting them twice.

Usage: python -m ca_ai.bench.showcase --company "CA AI LAB" [--agent v1]
"""
from __future__ import annotations

import argparse
import json
import sys
from dataclasses import asdict
from datetime import datetime, timezone
from pathlib import Path

from .tally_grade import grade, score
from .tally_run import DATA, RUNS, keep_awake

TWIN_LEFT_OUT = "Ledger amount in two columns.xlsx"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--company", default="CA AI LAB")
    args = ap.parse_args(argv)
    keep_awake()
    from ..sheet_import import SheetImportAgent
    from ..tally import TallyClient
    from .tally_lab import TallyLab

    key = json.loads((DATA / "key" / "expected.json").read_text(encoding="utf-8"))
    files = {p.name: p for p in (DATA / "files").rglob("*.xlsx")}
    order = [n for n, s in key["files"].items() if s["kind"] != "vouchers"] + \
            [n for n, s in key["files"].items() if s["kind"] == "vouchers" and n != TWIN_LEFT_OUT]
    lab = TallyLab(TallyClient("http://127.0.0.1:9000", timeout=120), args.company)
    lab.require_company()
    reset = lab.reset()
    print(f"emptied {args.company}: {reset['vouchers_deleted']} vouchers, {reset['ledgers_deleted']} ledgers deleted; "
          f"left: {', '.join(reset['ledgers_left']) or 'none'}", flush=True)
    agent = SheetImportAgent(educational_mode=True)
    reports = []
    for name in order:
        lab.require_company()
        rep = agent.import_file(files[name], lab)
        reports.append(asdict(rep))
        print(f"  {name}: {rep.summary()}", flush=True)
    snap = lab.snapshot()
    sub = {**key, "files": {n: key["files"][n] for n in order}}
    checks = [c for c in grade(sub, {n: snap for n in order}) if "isn't in the file" not in c.check
              and "date the file doesn't have" not in c.check]
    s = score(checks)
    out = RUNS / "showcase"
    out.mkdir(parents=True, exist_ok=True)
    result = {"company": args.company, "when_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
              "files_in_order": order, "left_out": {TWIN_LEFT_OUT: "same vouchers as 'Amount in Same Column'"},
              "ledgers_in_company": len(snap["ledgers"]), "vouchers_in_company": len(snap["vouchers"]),
              "records_check": {k: s[k] for k in ("checks", "passed", "score_pct", "blocked_checks")},
              "failed_checks": [c.__dict__ for c in checks if not c.passed and not c.blocked], "reports": reports}
    (out / "showcase.json").write_text(json.dumps(result, indent=2, ensure_ascii=False, default=str), encoding="utf-8")
    print(f"\n{args.company} now holds {len(snap['ledgers'])} ledgers and {len(snap['vouchers'])} vouchers "
          f"(left in place). Records from the files found: {s['passed']} of {s['checks']} checks "
          f"({s['score_pct']}%); {s['blocked_checks']} left out for educational mode.")
    print(f"saved {out / 'showcase.json'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
