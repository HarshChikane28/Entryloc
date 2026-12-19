"""Read-only probe of a QuickBooks Online SANDBOX company for audit mode. Run it by hand.

It captures the shapes that could not be confirmed offline (PROBE in docs/specs/audit-mode-and-reconciliation.md):
  - JournalReport: the column keys and row layout;
  - TransactionList with create_by / create_date / last_mod_by / last_mod_date columns;
  - TrialBalance at two dates;
  - CompanyInfo (FiscalYearStartMonth).

GET requests only, through the same read-only wrapper the product uses; production keys are refused. It uses the
connection already made in the Entryloc app (the token file is read by Entryloc's own code and never printed). Raw JSON
answers are saved under runs/qbo-audit-probe-<time>/ for the test fixtures.

    python scripts/probe_qbo_audit.py --realm <sandbox company id> --start 2025-04-01 --end 2025-04-30
"""
from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from ca_ai.journals.sources.guards import ReadOnlyQuickBooks  # noqa: E402
from ca_ai.journals.sources.qbo_reader import column_keys, flatten_report  # noqa: E402
from ca_ai.quickbooks import QuickBooksError  # noqa: E402
from ca_ai.service import default_quickbooks_client  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--realm", required=True, help="the QuickBooks sandbox company id")
    ap.add_argument("--start", required=True)
    ap.add_argument("--end", required=True)
    args = ap.parse_args()
    try:
        client = default_quickbooks_client(args.realm)
    except QuickBooksError as e:
        print(f"Can't use QuickBooks: {e}")
        return 1
    if client.oauth.keys.environment != "sandbox":
        print("Refused: this probe only runs against a sandbox company.")
        return 2
    qb = ReadOnlyQuickBooks(client)
    out = ROOT / "runs" / f"qbo-audit-probe-{datetime.now():%Y%m%d-%H%M%S}"
    out.mkdir(parents=True, exist_ok=True)

    def save(name: str, data) -> None:
        (out / f"{name}.json").write_text(json.dumps(data, indent=1, ensure_ascii=False), encoding="utf-8")

    try:
        info = qb.company_info()
        save("companyinfo", info)
        print(f"CompanyInfo: FiscalYearStartMonth={info.get('FiscalYearStartMonth')!r}")
        jr = qb.report("JournalReport", {"start_date": args.start, "end_date": args.end, "accounting_method": "Accrual"})
        save("journalreport", jr)
        rows = flatten_report(jr)
        print(f"JournalReport: columns {column_keys(jr)}; {len(rows)} data rows; first row {rows[:1]}")
        tl = qb.report("TransactionList", {"start_date": args.start, "end_date": args.end,
                                           "columns": "tx_date,txn_type,doc_num,create_by,create_date,last_mod_by,last_mod_date"})
        save("transactionlist", tl)
        print(f"TransactionList: columns {column_keys(tl)}; has create_date={'create_date' in column_keys(tl)}, "
              f"create_by={'create_by' in column_keys(tl)}")
        for label, d in (("end", args.end), ("start", args.start)):
            tb = qb.report("TrialBalance", {"start_date": args.start, "end_date": d, "accounting_method": "Accrual"})
            save(f"trialbalance-{label}", tb)
            print(f"TrialBalance to {d}: columns {column_keys(tb)}; {len(flatten_report(tb))} rows")
    except QuickBooksError as e:
        print(f"QuickBooks refused or failed: {e}")
        return 1
    print(f"Raw answers saved in {out}. Only GET requests were sent.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
