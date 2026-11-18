"""One trial entry asked for by Harsh (2026-11-17), into the test copy CA_AI_Test only:
an air conditioner bought for office use, paid in cash, 45,000, on 1-Apr-2024.

Ledger: "Air Conditioner" under Fixed Assets (created only if missing; an existing ledger is never altered).
Voucher: Purchase, Dr Air Conditioner 45,000 / Cr Cash 45,000, numbered with the next free Purchase number.
Then reads the company back and writes a report to D:\\ca-ai\\runs\\manual-entries\\ac-purchase-01.
"""
from __future__ import annotations

import json
from datetime import date
from decimal import Decimal
from pathlib import Path

from ca_ai.new_ledgers import to_tally_xml
from ca_ai.numbering import next_free
from ca_ai.tally import TallyClient, vouchers_xml
from ca_ai.vouchers import Entry, Voucher

COMPANY = "CA_AI_Test"
LEDGER, GROUP = "Air Conditioner", "Fixed Assets"
AMOUNT = Decimal("45000")
WHEN = date(2024, 4, 1)
NARRATION = "Purchase of air conditioner for office use, paid in cash (trial entry for Harsh, 2026-11-17)"
OUT = Path(r"D:\ca-ai\runs\manual-entries\ac-purchase-01")

t = TallyClient()
assert t.is_running(), "TallyPrime is not answering on port 9000"
report: dict = {"company": COMPANY}

before = {led.name: led.group for led in t.fetch_ledgers(COMPANY)}
assert "Cash" in before, "no Cash ledger in the company"
if LEDGER in before:
    report["ledger"] = f"already there under {before[LEDGER]}; left unchanged"
    assert before[LEDGER] == GROUP, f"{LEDGER} exists under {before[LEDGER]}, not {GROUP}: stopping"
else:
    out = t.import_masters(COMPANY, to_tally_xml(LEDGER, GROUP, {}, t.books_from(COMPANY)))
    report["ledger_import"] = out.as_dict()
    assert out.ok, f"ledger not created: {out.as_dict()}"

used = t.voucher_numbers(COMPANY, "Purchase", t.books_from(COMPANY))
number = next_free(used, 1)[0]
report["purchase_numbers_before"] = used
v = Voucher("Purchase", WHEN, NARRATION, [Entry(LEDGER, AMOUNT), Entry("Cash", -AMOUNT)], number=number)
assert v.is_balanced()
report["voucher_xml"] = vouchers_xml(COMPANY, [v])
out = t.import_vouchers(COMPANY, [v])
report["voucher_import"] = out.as_dict()
assert out.ok, f"voucher not posted: {out.as_dict()}"

after = {led.name: led.group for led in t.fetch_ledgers(COMPANY)}
report["ledger_after"] = {LEDGER: after.get(LEDGER)}
report["purchase_numbers_after"] = t.voucher_numbers(COMPANY, "Purchase", t.books_from(COMPANY))
report["voucher"] = {"type": "Purchase", "number": number, "date": WHEN.isoformat(),
                     "debit": {LEDGER: str(AMOUNT)}, "credit": {"Cash": str(AMOUNT)}, "narration": NARRATION}
OUT.mkdir(parents=True, exist_ok=True)
(OUT / "report.json").write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
print(json.dumps({k: report[k] for k in report if k != "voucher_xml"}, indent=2, ensure_ascii=False))
