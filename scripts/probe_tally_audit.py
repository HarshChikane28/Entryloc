"""Read-only probe of TallyPrime for audit mode. Run it by hand, on a TEST company only.

It sends ONE small request at a time, each with a short timeout (default 45 s), and STOPS at the first request that
doesn't answer: it never sends a second request to a TallyPrime that didn't answer the first (on 2026-12-18 a
period-bounded Ledger collection fetching CLOSINGBALANCE left TallyPrime unresponsive for over ten minutes; that
request is no longer sent anywhere). The steps, from the cheapest:
  1. the company list and its financial-year field (NAME, BOOKSFROM, STARTINGFROM);
  2. the ledger names and groups (a Ledger collection of NAME, PARENT: no period, no balances);
  3. one month of the Day Book (are ENTEREDBY / ALTEREDBY there? are ACCOUNTINGALLOCATIONS repeated on item invoices?);
  4. the Trial Balance report for that month, asked ledger by ledger with opening and closing columns: the only source of
     balances audit mode uses. The probe prints the ledger count, the first rows, and whether opening and closing each
     add up to zero. Only if that is unusable does it send the plain group-wise report once more (4b) to compare.
  5. for the GST purchase register: PARTYGSTIN / REFERENCE / REFERENCEDATE on the Purchase vouchers already fetched in
     step 3, and one Ledger collection of NAME, PARENT, PARTYGSTIN, GSTDUTYHEAD (no period, no balances).

It sends only Export requests, through the same read-only guard the product uses, and only for the companies named
below. Raw answers are saved under runs/audit-probe-<time>/ for the fixtures. Nothing is written to TallyPrime.
Audit mode's live Tally reading (CA_AI_AUDIT_LIVE) stays off until this probe passes on a test company.

    python scripts/probe_tally_audit.py --company "CA AI LAB" [--month 2025-04] [--url http://127.0.0.1:9000]
                                        [--timeout 45]
"""
from __future__ import annotations

import argparse
import sys
import xml.etree.ElementTree as ET
from calendar import monthrange
from datetime import datetime, date
from decimal import Decimal, InvalidOperation
from xml.sax.saxutils import escape
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from ca_ai.journals.sources.guards import ReadOnlyTally  # noqa: E402
from ca_ai.journals.sources.tally_reader import _collection, daybook_request, trial_balance_request  # noqa: E402
from ca_ai.tally import TallyClient, TallyError, sanitize  # noqa: E402

ALLOWED = {"CA AI LAB", "CA_AI_Test"}


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--company", required=True)
    ap.add_argument("--month", help="YYYY-MM to read from the Day Book (default: the company's first month with vouchers is not "
                                    "guessed; give it)", default=None)
    ap.add_argument("--url", default="http://127.0.0.1:9000")
    ap.add_argument("--timeout", type=float, default=45, help="seconds to wait for each request (default 45)")
    args = ap.parse_args()
    if args.company not in ALLOWED:
        print(f"Refused: this probe only reads {sorted(ALLOWED)}, not {args.company!r}.")
        return 2
    tally = ReadOnlyTally(TallyClient(args.url, timeout=args.timeout))
    out = ROOT / "runs" / f"audit-probe-{datetime.now():%Y%m%d-%H%M%S}"
    out.mkdir(parents=True, exist_ok=True)

    class NoAnswer(Exception):
        """TallyPrime didn't answer in time: the probe stops here and sends nothing more."""

    def ask(name: str, xml: str) -> ET.Element | None:
        print(f"[{name}] sending (waits at most {args.timeout:g} s) ...", flush=True)
        try:
            raw = tally.send(xml)
        except TallyError as e:
            print(f"[{name}] NO ANSWER: {e}")
            print("Stopping: no further request is sent to a TallyPrime that did not answer. Check TallyPrime by hand "
                  "(it may need restarting) before running the probe again.")
            raise NoAnswer from None
        (out / f"{name}.xml").write_text(raw, encoding="utf-8")
        try:
            return ET.fromstring(sanitize(raw))
        except ET.ParseError as e:
            print(f"[{name}] answered, but not XML ({e}); saved raw text")
            return None

    try:
        loaded = tally.loaded_companies()
    except TallyError as e:
        print(f"TallyPrime isn't reachable: {e}")
        return 1
    if args.company not in loaded:
        print(f"Open {args.company!r} in TallyPrime first (open now: {sorted(loaded)}). Nothing was sent.")
        return 1
    try:
        return run(args, ask, out)
    except NoAnswer:
        print(f"Answers received so far are saved in {out}.")
        return 3


def plain_trial_balance_request(company: str, frm: date, to: date) -> str:
    """The first, group-wise form (it answered on 2026-12-18 with nested groups and closing columns only)."""
    return ("<ENVELOPE><HEADER><TALLYREQUEST>Export Data</TALLYREQUEST></HEADER><BODY><EXPORTDATA><REQUESTDESC>"
            f"<REPORTNAME>Trial Balance</REPORTNAME><STATICVARIABLES><SVCURRENTCOMPANY>{escape(company)}</SVCURRENTCOMPANY>"
            f"<SVFROMDATE>{frm:%Y%m%d}</SVFROMDATE><SVTODATE>{to:%Y%m%d}</SVTODATE><EXPLODEFLAG>Yes</EXPLODEFLAG>"
            "<SVEXPORTFORMAT>$$SysName:XML</SVEXPORTFORMAT></STATICVARIABLES></REQUESTDESC></EXPORTDATA></BODY></ENVELOPE>")


def report_trial_balance(tb: ET.Element | None, ledger_root: ET.Element | None, label: str) -> bool:
    """Print what the Trial Balance answer looks like and say whether the reader could use it (ledger-wise, with
    opening and closing columns, every row a ledger or group, Dr/Cr never both on a row, both sets summing to zero)."""
    if tb is None:
        print(f"[{label}] no usable answer")
        return False
    ledgers = {(l.get("NAME") or "").strip() for l in ledger_root.iter("LEDGER")} if ledger_root is not None else set()
    names = [" ".join((n.text or "").split()) for n in tb.iter("DSPDISPNAME")]
    infos = list(tb.iter("DSPACCINFO"))
    print(f"[{label}] {len(names)} row(s), {len(infos)} amount block(s); {sum(1 for n in names if n in ledgers)} of them are ledgers "
          f"(the company has {len(ledgers)})")
    has_open = any(i.find("DSPOPDRAMT") is not None or i.find("DSPOPCRAMT") is not None for i in infos)
    print(f"[{label}] opening columns present: {has_open}")

    def num(info, tag):
        el = info.find(tag)
        raw = ((el.findtext(tag + "A") if el is not None else None) or (el.text if el is not None else "") or "").strip()
        try:
            return Decimal(raw or "0")
        except InvalidOperation:
            return Decimal(0)
    both = 0
    sums = {"opening": Decimal(0), "closing": Decimal(0)}
    for name, info in zip(names, infos):
        if name not in ledgers:
            continue  # group rows are skipped, as the reader skips them
        od, oc, cd, cc = (num(info, t) for t in ("DSPOPDRAMT", "DSPOPCRAMT", "DSPCLDRAMT", "DSPCLCRAMT"))
        both += bool((od and oc) or (cd and cc))
        sums["opening"] += od + oc
        sums["closing"] += cd + cc
    for k, v in sums.items():
        print(f"[{label}] ledger rows, {k}: sum {v} ({'adds up to zero' if v == 0 else 'DOES NOT ADD UP TO ZERO'})")
    print(f"[{label}] ledger rows carrying both a Dr and a Cr figure: {both}")
    print(f"[{label}] first rows: " + "; ".join(
        f"{n}: " + ",".join(f"{c.tag}={(c.findtext(c.tag + 'A') or '').strip() or '-'}" for c in i) for n, i in list(zip(names, infos))[:5]))
    usable = has_open and both == 0 and sums["opening"] == 0 and sums["closing"] == 0 and any(n in ledgers for n in names)
    print(f"[{label}] Entryloc {'CAN' if usable else 'CANNOT'} use this answer")
    return usable


def run(args, ask, out: Path) -> int:
    root = ask("1-company", _collection("CaAiJtCompany", "Company", "NAME, BOOKSFROM, STARTINGFROM"))
    start = None
    if root is not None:
        # The answer starts with a CMPINFO header whose <COMPANY>0</COMPANY> counts are not companies: count only
        # the COMPANY elements that carry a NAME.
        companies = [c for c in root.iter("COMPANY") if (c.get("NAME") or "").strip()]
        print(f"[1] {len(companies)} company(ies) listed: {[c.get('NAME') for c in companies]}")
        for c in companies:
            if (c.get("NAME") or "").strip() == args.company:
                print(f"[1] BOOKSFROM={c.findtext('BOOKSFROM')!r} STARTINGFROM={c.findtext('STARTINGFROM')!r}")
                start = (c.findtext("STARTINGFROM") or c.findtext("BOOKSFROM") or "").strip()
        if not start:
            print("[1] STARTINGFROM and BOOKSFROM are both missing: the financial-year start must come from another field.")
    if not args.month:
        print("Give --month YYYY-MM (a month of the company that has vouchers) to continue with steps 2 to 4.")
        return 0
    y, m = map(int, args.month.split("-"))
    first, last = date(y, m, 1), date(y, m, monthrange(y, m)[1])

    led = ask("2-ledgers", _collection("CaAiJtLedgers", "Ledger", "NAME, PARENT", args.company))
    if led is not None:
        names = [(l.get("NAME") or "").strip() for l in led.iter("LEDGER") if (l.get("NAME") or "").strip()]
        print(f"[2] {len(names)} ledger(s) with a name and group")

    day = ask("3-daybook", daybook_request(args.company, first, last))
    if day is not None:
        vouchers = list(day.iter("VOUCHER"))
        print(f"[3] {len(vouchers)} voucher(s) in {args.month}")
        print(f"[3] ENTEREDBY present on {sum(1 for v in vouchers if v.find('ENTEREDBY') is not None)}; "
              f"ALTEREDBY on {sum(1 for v in vouchers if v.find('ALTEREDBY') is not None)}")
        both = [v for v in vouchers if v.findall('ALLINVENTORYENTRIES.LIST') or v.findall('INVENTORYENTRIES.LIST')]
        dup = sum(1 for v in both if any(i.findall('ACCOUNTINGALLOCATIONS.LIST')
                                          for i in v.findall('ALLINVENTORYENTRIES.LIST') + v.findall('INVENTORYENTRIES.LIST')))
        print(f"[3] item vouchers: {len(both)}, with ACCOUNTINGALLOCATIONS inside the items: {dup}")
        print(f"[3] ledger-entry tag names seen: "
              f"{sorted({c.tag for v in vouchers for c in v if c.tag.endswith('LEDGERENTRIES.LIST')})}")

    ok = report_trial_balance(ask("4-trial-balance", trial_balance_request(args.company, first, last)), led, "4")
    if not ok:
        print("[4] the ledger-wise request did not give a usable answer; sending the plain group-wise report once (4b) to compare")
        report_trial_balance(ask("4b-trial-balance-plain", plain_trial_balance_request(args.company, first, last)), led, "4b")
    if day is not None:  # step 5 reads fields from the Day Book already fetched: no extra request
        pur = [v for v in day.iter("VOUCHER") if (v.findtext("VOUCHERTYPENAME") or v.get("VCHTYPE") or "").strip().lower() in ("purchase", "debit note")]
        print(f"[5] {len(pur)} Purchase/Debit Note voucher(s); PARTYGSTIN on {sum(1 for v in pur if (v.findtext('PARTYGSTIN') or '').strip())}, "
              f"REFERENCE on {sum(1 for v in pur if (v.findtext('REFERENCE') or '').strip())}, "
              f"REFERENCEDATE on {sum(1 for v in pur if (v.findtext('REFERENCEDATE') or '').strip())}")
    gled = ask("5-gst-ledgers", _collection("CaAiRcLedgers", "Ledger", "NAME, PARENT, PARTYGSTIN, GSTDUTYHEAD", args.company))
    if gled is not None:
        leds = list(gled.iter("LEDGER"))
        print(f"[5] ledgers with PARTYGSTIN: {sum(1 for l in leds if (l.findtext('PARTYGSTIN') or '').strip())}; "
              f"with GSTDUTYHEAD: {sorted({(l.findtext('GSTDUTYHEAD') or '').strip() for l in leds if (l.findtext('GSTDUTYHEAD') or '').strip()})}")
    print(f"Raw answers saved in {out}. Nothing was written to TallyPrime.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
