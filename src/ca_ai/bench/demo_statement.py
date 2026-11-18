"""Build a bank statement and its answer key from Tally's own demo company (Venkateshwara Traders, TallyPrime_Demo.zip,
downloaded from Tally's support-files page on 2026-11-17). Nothing is invented: every line is one of the demo's own
vouchers that moves money through its bank account, and every word in a line comes from that voucher in Tally.

- Date, amount and direction: the voucher's own (money out = withdrawal, money in = deposit).
- Narration: the voucher's bank allocation as Tally holds it (transaction type, the "favouring" name, the other bank's
  name) or, when there is none, the voucher's own narration. A line with neither keeps an empty narration, as a bare
  bank line would be; nothing is added.
- Answer key: the ledger the demo's bookkeeper booked the line to, and that ledger's group.
- Left out: vouchers of 0.00 (they move no money).

Usage: python -m ca_ai.bench.demo_statement [--company "Venkateshwara Traders"] [--bank "Bank of Baroda-Savings A/c"]
Writes D:\\ca-ai\\testdata\\tally-demo\\statement\\{statement.csv, key.json}.
"""
from __future__ import annotations

import argparse
import csv
import json
import sys
from decimal import Decimal
from pathlib import Path

OUT = Path(r"D:\ca-ai\testdata\tally-demo\statement")


def build(company: str, bank: str) -> dict:
    from ..tally import TallyClient
    from .tally_lab import TallyLab, amount_side, iso_date

    client = TallyClient("http://127.0.0.1:9000", timeout=120)
    books_from = client.books_from(company)
    lab = TallyLab(client, company, books_from=books_from, to_date="20991231")
    groups = {led.name: led.group for led in client.fetch_ledgers(company)}
    lines, skipped = [], []
    for vt in ("Payment", "Receipt", "Contra", "Journal"):
        for el in lab.register(vt).iter("VOUCHER"):
            entries = [(" ".join((e.findtext("LEDGERNAME") or "").split()), *amount_side(e.findtext("AMOUNT")))
                       for e in el.iter("ALLLEDGERENTRIES.LIST")]
            mine = [e for e in entries if e[0] == bank]
            others = [e for e in entries if e[0] != bank]
            if not mine:
                continue
            amount, side = mine[0][1], mine[0][2]
            record = {"voucher_type": vt, "voucher_number": (el.findtext("VOUCHERNUMBER") or "").strip(),
                      "date": iso_date(el.findtext("DATE"))}
            if Decimal(amount) == 0 or len(others) != 1:
                skipped.append({**record, "why": "amount 0.00" if Decimal(amount) == 0 else "more than one other ledger"})
                continue
            parts = []
            for alloc in el.iter("BANKALLOCATIONS.LIST"):
                for tag in ("TRANSACTIONTYPE", "PAYMENTFAVOURING", "BANKNAME", "INSTRUMENTNUMBER"):
                    value = " ".join((alloc.findtext(tag) or "").split())
                    if value and value not in parts:
                        parts.append(value)
            narration = " - ".join(parts) or " ".join((el.findtext("NARRATION") or "").split())
            lines.append({**record, "narration": narration,
                          "withdrawal": amount if side == "Cr" else "", "deposit": amount if side == "Dr" else "",
                          "ledger": others[0][0], "group": groups.get(others[0][0], "")})
    lines.sort(key=lambda r: (r["date"], r["voucher_type"], r["voucher_number"]))
    return {"source": {"company": company, "bank_ledger": bank, "books_from": books_from,
                       "zip": "https://mirror.tallysolutions.com/Downloads/sample_demo_data/TallyPrime_Demo.zip"},
            "lines": lines, "skipped": skipped}


def write(data: dict) -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    with (OUT / "statement.csv").open("w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(["Date", "Narration", "Withdrawal Amt.", "Deposit Amt."])
        for r in data["lines"]:
            d = r["date"].split("-")
            w.writerow([f"{d[2]}/{d[1]}/{d[0]}", r["narration"], r["withdrawal"], r["deposit"]])
    (OUT / "key.json").write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--company", default="Venkateshwara Traders")
    ap.add_argument("--bank", default="Bank of Baroda-Savings A/c")
    args = ap.parse_args(argv)
    data = build(args.company, args.bank)
    write(data)
    lines = data["lines"]
    print(f"{len(lines)} statement lines ({sum(bool(r['withdrawal']) for r in lines)} out, "
          f"{sum(bool(r['deposit']) for r in lines)} in), {len(data['skipped'])} left out; "
          f"{sum(not r['narration'] for r in lines)} lines have no text in Tally; "
          f"{len({r['ledger'] for r in lines})} different ledgers. Written to {OUT}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
