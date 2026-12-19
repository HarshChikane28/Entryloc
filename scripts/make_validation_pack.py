"""Make the synthetic validation pack for audit mode (journal testing): Northgate Trading Ltd, a made-up company.

Deterministic: random.Random(20260331). Run it once; the output is committed under
src/ca_ai/samples/journal_testing/. A test regenerates it into a temporary folder and checks the files are byte-identical.

    python scripts/make_validation_pack.py [output folder]

Every name in the output is fictitious. The planted journals are the ones the tests are expected to flag; the
expected results come from this file's own list of them, not from running the tests.
"""
from __future__ import annotations

import hashlib
import json
import random
import sys
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path

SEED = 20260331
START, END = date(2025, 4, 1), date(2026, 3, 31)
LAST_BACKGROUND_DAY = date(2026, 3, 26)
BANNER = ("# SYNTHETIC SAMPLE DATA: Northgate Trading Ltd and every name in this file are fictitious. "
          "Made by scripts/make_validation_pack.py.")
GL_COLUMNS = ["journal_id", "line_no", "posting_date", "entry_date", "document_date", "journal_type", "source",
              "document_ref", "account_code", "account_name", "debit", "credit", "description", "entered_by"]
TB_COLUMNS = ["account_code", "account_name", "account_class", "opening_balance", "closing_balance"]
D = Decimal
CENT = D("0.01")

CHART = [("1000", "Bank Current Account", "cash"), ("1010", "Petty Cash", "cash"), ("1100", "Trade Debtors", "receivable"),
         ("1200", "Stock", "asset"), ("2100", "Trade Creditors", "payable"), ("2200", "VAT Control", "tax"),
         ("2300", "PAYE and NI", "liability"), ("2900", "Suspense", "suspense"), ("3000", "Share Capital", "equity"),
         ("3100", "Retained Earnings", "equity"), ("4000", "Sales", "revenue"), ("4100", "Other Income", "revenue"),
         ("5000", "Purchases", "expense"), ("6000", "Wages and Salaries", "expense"), ("6100", "Rent", "expense"),
         ("6200", "Light and Heat", "expense"), ("6300", "Office Costs", "expense"), ("6900", "Sundry Write-offs", "expense")]
NAMES = {c: n for c, n, _ in CHART}
OPENING = {"1000": D("18240.55"), "1010": D("150.00"), "1100": D("32415.20"), "1200": D("12000.00"),
           "2100": D("-21310.75"), "2200": D("-4120.40"), "2300": D("-2980.10"), "3000": D("-1000.00"),
           "3100": D("-33394.50")}
assert sum(OPENING.values()) == 0
CUSTOMERS = ["Westfield Retail", "Harbour Foods Ltd", "Brookline Stores", "Kestrel Interiors"]
SUPPLIERS = ["Oakfield Packaging", "Westbrook Supplies", "Lymewood Paper", "Calder Freight"]

# England and Wales bank holidays in the period (same list as ca_ai.journals.presets)
HOLIDAYS = {date.fromisoformat(d) for d in
            ["2025-04-18", "2025-04-21", "2025-05-05", "2025-05-26", "2025-08-25", "2025-12-25", "2025-12-26",
             "2026-01-01", "2026-04-03", "2026-04-06"]}


def is_business_day(d: date) -> bool:
    return d.weekday() < 5 and d not in HOLIDAYS


def next_business_day(d: date) -> date:
    while not is_business_day(d):
        d += timedelta(days=1)
    return d


class J:
    """One journal: lines are (account, debit-positive amount)."""

    def __init__(self, jid, jtype, source, posting, lines, narration, user, *, entry=None, doc=None, ref=None,
                 line_desc=None):
        self.id, self.jtype, self.source, self.posting = jid, jtype, source, posting
        self.entry, self.doc = entry or posting, doc or posting
        self.ref = jid if ref is None else ref
        self.lines, self.narration, self.user = lines, narration, user
        self.line_desc = narration if line_desc is None else line_desc
        assert sum(a for _, a in lines) == 0 or jid == "JNL-0007", jid  # the unbalanced variant breaks one on purpose

    @property
    def value(self) -> D:
        return sum((a for _, a in self.lines if a > 0), D("0"))


def money(x: D) -> str:
    return f"{x:.2f}"


def vat(net: D) -> D:
    return (net * D("0.20")).quantize(CENT, rounding=ROUND_HALF_UP)


def build_background(rng: random.Random) -> list[J]:
    days = [START + timedelta(days=i) for i in range((LAST_BACKGROUND_DAY - START).days + 1)]
    days = [d for d in days if is_business_day(d)]
    used: set[tuple[date, D]] = set()

    def pick_dates(n: int) -> list[date]:
        return sorted(rng.choice(days) for _ in range(n))

    def fresh(day: date, make) -> tuple[D, list]:
        """make() -> (value, lines); retry until the value has pence, is under 20,000 and is unique on its day."""
        while True:
            value, lines = make()
            if value % 1 != 0 and value < D("20000") and (day, value) not in used:
                used.add((day, value))
                return value, lines

    out: list[J] = []
    counters = {"SI": 0, "RC": 0, "PI": 0, "PY": 0}

    def next_id(prefix: str) -> str:
        counters[prefix] += 1
        return f"{prefix}-{counters[prefix]:04d}"

    plan: list[tuple[date, str, dict]] = []
    for d in pick_dates(180):
        plan.append((d, "SI", {}))
    for d in pick_dates(150):
        plan.append((d, "RC", {}))
    pi_kinds = ["6100"] * 12 + ["6200"] * 12 + ["6300"] * 24 + ["5000"] * 102
    rng.shuffle(pi_kinds)
    for d, kind in zip(pick_dates(150), pi_kinds):
        plan.append((d, "PI", {"account": kind}))
    months = [(2025, m) for m in range(4, 13)] + [(2026, m) for m in range(1, 4)]
    wage_days = []
    for y, m in months:
        cand = [d for d in days if (d.year, d.month) == (y, m) and d.day >= 24] or [d for d in days if (d.year, d.month) == (y, m)]
        wage_days.append(rng.choice(cand))
    paye_days = [date(2025, 4, 22), date(2025, 7, 22), date(2025, 10, 22), date(2026, 1, 22)]
    py_kinds = [("creditor", d) for d in pick_dates(134)] + [("wages", d) for d in wage_days] + [("paye", d) for d in paye_days]
    for kind, d in sorted(py_kinds, key=lambda t: t[1]):
        plan.append((d, "PY", {"kind": kind}))
    plan.sort(key=lambda t: (t[0], t[1]))
    for day, prefix, info in plan:
        jid = next_id(prefix)
        if prefix == "SI":
            party = rng.choice(CUSTOMERS)

            def make():
                net = D(rng.randint(5000, 1_500_000)) / 100
                gross = net + vat(net)
                return gross, [("1100", gross), ("4000", -net), ("2200", -vat(net))]
            _, lines = fresh(day, make)
            out.append(J(jid, "SI", "sales", day, lines, f"Sales invoice {jid} {party}", None))
        elif prefix == "RC":
            party = rng.choice(CUSTOMERS)

            def make():
                v = D(rng.randint(10000, 1_900_000)) / 100
                return v, [("1000", v), ("1100", -v)]
            _, lines = fresh(day, make)
            out.append(J(jid, "RC", "receipts", day, lines, f"Receipt {jid} {party}", None))
        elif prefix == "PI":
            acct = info["account"]
            party = {"6100": "Avonmere Properties", "6200": "Northern Power"}.get(acct) or rng.choice(SUPPLIERS)

            def make():
                net = D(rng.randint(3000, 1_200_000)) / 100
                gross = net + vat(net)
                return gross, [(acct, net), ("2200", vat(net)), ("2100", -gross)]
            _, lines = fresh(day, make)
            out.append(J(jid, "PI", "purchases", day, lines, f"Purchase invoice {jid} {party}", None))
        else:
            kind = info["kind"]
            if kind == "creditor":
                party = rng.choice(SUPPLIERS)

                def make():
                    v = D(rng.randint(10000, 1_900_000)) / 100
                    return v, [("2100", v), ("1000", -v)]
                text, acct = f"Payment {jid} {party}", "2100"
            elif kind == "wages":
                def make():
                    v = D(rng.randint(800_000, 1_200_000)) / 100
                    return v, [("6000", v), ("1000", -v)]
                text = f"Net wages {day.strftime('%B %Y')}"
            else:
                def make():
                    v = D(rng.randint(250_000, 450_000)) / 100
                    return v, [("2300", v), ("1000", -v)]
                text = "PAYE and NI payment to HMRC"
            _, lines = fresh(day, make)
            out.append(J(jid, "PY", "payments", day, lines, text, None))
    # the 12 monthly manual journals
    for m, (y, mo) in enumerate(months, 1):
        day = next_business_day(date(y, mo, 20))
        v = D("2400.00") + D(m) * D("1.11")
        used.add((day, v))
        out.append(J(f"JNL-{m:04d}", "JNL", "manual", day, [("6000", v), ("2300", -v)],
                     f"Monthly payroll journal {y}-{mo:02d}", None))
    out.sort(key=lambda j: (j.posting, j.id))
    for i, j in enumerate(out):
        j.user = "jsmith" if i % 2 == 0 else "akhan"
    return out


def planted() -> list[J]:
    d = date
    rows = [
        ("JNL-0013", "JNL", "manual", d(2025, 6, 14), [("6300", D("1234.56")), ("2100", D("-1234.56"))], "Accrue stationery costs June", "jsmith", {}),
        ("JNL-0014", "JNL", "manual", d(2025, 12, 25), [("6200", D("845.23")), ("6300", D("-845.23"))], "Correct light and heat coding", "akhan", {}),
        ("JNL-0015", "JNL", "manual", d(2025, 9, 10), [("6300", D("5000.00")), ("2100", D("-5000.00"))], "Management charge accrual", "jsmith", {}),
        ("JNL-0016", "JNL", "manual", d(2026, 3, 30), [("6200", D("3456.78")), ("2100", D("-3456.78"))], "Year-end accrual electricity", "akhan", {}),
        ("JNL-0017", "JNL", "manual", d(2026, 3, 31), [("6000", D("7321.09")), ("2100", D("-7321.09"))], "Bonus provision", "jsmith", {"entry": d(2026, 4, 14)}),
        ("JNL-0018", "JNL", "manual", d(2025, 7, 15), [("6100", D("2150.40")), ("6300", D("-2150.40"))], "Reclassify rent deposit", "jsmith", {"entry": d(2025, 10, 1)}),
        ("PI-0151", "PI", "purchases", d(2025, 11, 12), [("5000", D("1820.15")), ("2200", D("364.03")), ("2100", D("-2184.18"))],
         "Purchase invoice PI-0151 Oakfield Packaging", "akhan", {"doc": d(2025, 8, 1), "ref": "OP-2290"}),
        ("PI-0152", "PI", "purchases", d(2026, 1, 14), [("5000", D("4210.50")), ("2200", D("842.10")), ("2100", D("-5052.60"))],
         "Purchase invoice Westbrook Supplies WS-4471", "jsmith", {"ref": "WS-4471"}),
        ("PI-0153", "PI", "purchases", d(2026, 1, 14), [("5000", D("4210.50")), ("2200", D("842.10")), ("2100", D("-5052.60"))],
         "Purchase invoice Westbrook Supplies WS-4471", "jsmith", {"ref": "WS-4471"}),
        ("JNL-0019", "JNL", "manual", d(2025, 10, 8), [("4000", D("3140.25")), ("4100", D("-3140.25"))], "Reallocate sales to other income", "tmorgan", {}),
        ("JNL-0020", "JNL", "manual", d(2025, 11, 19), [("1010", D("250.75")), ("1000", D("-250.75"))], "Petty cash top up", "tmorgan", {}),
        ("JNL-0021", "JNL", "manual", d(2026, 2, 11), [("4000", D("1615.42")), ("1100", D("-1615.42"))], "Credit note correction Westfield Retail", "jsmith", {}),
        ("JNL-0022", "JNL", "manual", d(2026, 2, 18), [("1000", D("87.31")), ("1100", D("-87.31"))], "Unallocated customer receipt", "akhan", {}),
        ("JNL-0023", "JNL", "manual", d(2025, 12, 3), [("6900", D("412.88")), ("1100", D("-412.88"))], "Write off old debtor balance", "jsmith", {}),
        ("JNL-0024", "JNL", "manual", d(2026, 1, 21), [("6300", D("318.64")), ("6200", D("-318.64"))], "adj", "akhan", {}),
        ("JNL-0025", "JNL", "manual", d(2025, 8, 13), [("2900", D("1975.30")), ("1100", D("-1975.30"))], "Customer balance moved to suspense pending query", "jsmith", {}),
        ("SI-0181", "SI", "sales", d(2025, 10, 22), [("1100", D("61523.46")), ("4000", D("-51269.55")), ("2200", D("-10253.91"))],
         "Sales invoice SI-0181 Harbour Foods Ltd", "akhan", {}),
        ("SI-0182", "SI", "sales", d(2025, 11, 5), [("1100", D("1446.18")), ("4000", D("-1205.15")), ("2200", D("-241.03"))],
         "Sales invoice SI-0182 Westfield Retail", "jsmith", {}),
        ("SI-0184", "SI", "sales", d(2025, 11, 6), [("1100", D("2778.66")), ("4000", D("-2315.55")), ("2200", D("-463.11"))],
         "Sales invoice SI-0184 Harbour Foods Ltd", "akhan", {}),
    ]
    return [J(jid, t, src, p, lines, n, u, **kw) for jid, t, src, p, lines, n, u, kw in rows]


def build_journals() -> list[J]:
    rng = random.Random(SEED)
    background = build_background(rng)
    extra = planted()
    allj = background + extra
    # invariants the generator promises (see the spec): fail loudly rather than write a pack that breaks them
    assert len(background) == 642 and len(allj) == 661
    seen: dict[tuple, str] = {}
    for j in allj:
        key = (j.posting, j.value)
        if key in seen:
            assert {seen[key], j.id} == {"PI-0152", "PI-0153"}, f"{j.id} and {seen[key]} share a date and value"
        seen[key] = j.id
    for j in background:
        assert j.posting.weekday() < 5 and j.posting not in HOLIDAYS and START <= j.posting <= LAST_BACKGROUND_DAY, j.id
        assert j.value % 1 != 0 and j.value < D("20000") or j.id.startswith("JNL"), j.id
        assert j.user in ("jsmith", "akhan") and len(j.narration) >= 10 and j.ref == j.id
    counts: dict[str, int] = {}
    for j in allj:
        for a, _ in j.lines:
            counts[a] = counts.get(a, 0) + 1
    for a in ("1000", "1100", "2100", "2200", "2300", "4000", "5000", "6000", "6100", "6200", "6300"):
        assert counts[a] >= 12, a
    for a in ("1010", "2900", "4100", "6900"):
        assert counts[a] == 1, a  # only the planted journal uses it
    for prefix, top in (("SI", 184), ("RC", 150), ("PI", 153), ("PY", 150), ("JNL", 25)):
        nums = sorted(int(j.id.split("-")[1]) for j in allj if j.id.startswith(prefix + "-"))
        want = [n for n in range(1, top + 1) if not (prefix == "SI" and n == 183)]
        assert nums == want, prefix
    allj.sort(key=lambda j: (j.posting, j.id))
    return allj


def gl_csv(journals: list[J], unbalance_jnl7: bool = False) -> str:
    import csv
    import io
    buf = io.StringIO()
    buf.write(BANNER + "\n")
    w = csv.writer(buf, lineterminator="\n")
    w.writerow(GL_COLUMNS)
    for j in journals:
        for n, (acct, amt) in enumerate(j.lines, 1):
            if unbalance_jnl7 and j.id == "JNL-0007" and amt < 0:
                amt = -(j.value - D("0.06"))
            w.writerow([j.id, n, j.posting.isoformat(), j.entry.isoformat(), j.doc.isoformat(), j.jtype, j.source, j.ref,
                        acct, NAMES[acct], money(amt) if amt > 0 else "", money(-amt) if amt < 0 else "", j.line_desc, j.user])
    return buf.getvalue()


def tb_csv(journals: list[J]) -> str:
    import csv
    import io
    move = {c: D("0.00") for c, _, _ in CHART}
    for j in journals:
        for a, amt in j.lines:
            move[a] += amt
    buf = io.StringIO()
    buf.write(BANNER + "\n")
    w = csv.writer(buf, lineterminator="\n")
    w.writerow(TB_COLUMNS)
    for code, name, cls in CHART:
        op = OPENING.get(code, D("0.00"))
        w.writerow([code, name, cls, money(op), money(op + move[code])])
    return buf.getvalue()


def expected(journals: list[J]) -> dict:
    manual = [j for j in journals if j.source == "manual"]
    assert len(manual) == 25
    n = len(journals)
    pops = {t: n for t in ("JT01", "JT02", "JT03", "JT04", "JT05", "JT06", "JT07", "JT08", "JT09", "JT12", "JT13", "JT14",
                           "JT15", "JT16", "JT17")}
    pops.update({"JT10": 25, "JT11": 25})
    hits = {"JT01": [], "JT02": ["JNL-0013"], "JT03": ["JNL-0014"], "JT04": ["JNL-0015"], "JT05": ["JNL-0016", "JNL-0017"],
            "JT06": ["JNL-0017"], "JT07": ["JNL-0018"], "JT08": ["PI-0151"], "JT09": ["JNL-0019", "JNL-0020"],
            "JT10": ["JNL-0019", "JNL-0021"], "JT11": ["JNL-0020", "JNL-0022"],
            "JT12": ["JNL-0019", "JNL-0020", "JNL-0023", "JNL-0025"], "JT13": ["PI-0152", "PI-0153"], "JT14": ["JNL-0024"],
            "JT15": ["JNL-0025"], "JT16": [], "JT17": ["SI-0181"]}
    tests = {}
    for t in [f"JT{i:02d}" for i in range(1, 19)]:
        if t == "JT18":
            tests[t] = {"status": "not_applicable"}
        elif t == "JT16":
            tests[t] = {"status": "run", "population": n, "exceptions": [], "subjects": ["SI-0183 missing"]}
        else:
            tests[t] = {"status": "run", "population": pops[t], "exceptions": hits[t]}
    tests["JT13"]["groups"] = 1
    main = {"completeness": {"status": "complete", "accounts_differ": 0, "differences": {}, "journals_unbalanced": 0},
            "counts": {"journals": n, "outside_period": 0, "rejected": 0}, "tests": tests}
    incomplete = {"completeness": {"status": "not_complete", "accounts_differ": 2,
                                   "differences": {"6000": "2405.55", "2300": "-2405.55"}, "journals_unbalanced": 0},
                  "counts": {"journals": n - 1, "outside_period": 0, "rejected": 0}, "tests": None, "gated": True}
    unbalanced_tests = json.loads(json.dumps(tests))
    unbalanced_tests["JT01"]["exceptions"] = ["JNL-0007"]
    unbalanced_tests["JT01"]["facts"] = {"debits": "2407.77", "credits": "2407.71", "difference": "0.06"}
    unbalanced = {"completeness": {"status": "not_complete", "accounts_differ": 1, "differences": {"2300": "-0.06"},
                                   "journals_unbalanced": 1, "reasons_contain": ["don't balance", "debits exceed credits by 0.06"]},
                  "counts": {"journals": n, "outside_period": 0, "rejected": 0}, "tests": unbalanced_tests,
                  "override_reason": "validation pack variant: unbalanced"}
    return {"pack": "northgate", "synthetic": "Northgate Trading Ltd is fictitious", "rules_version": "jt-2",
            "period": {"start": START.isoformat(), "end": END.isoformat()}, "jurisdiction": "uk",
            "params": {"large_amount": "50000"},
            "files": {"main": {"gl": "northgate_gl_SYNTHETIC.csv", "tb": "northgate_tb_SYNTHETIC.csv"},
                      "incomplete": {"gl": "northgate_gl_incomplete_SYNTHETIC.csv", "tb": "northgate_tb_SYNTHETIC.csv"},
                      "unbalanced": {"gl": "northgate_gl_unbalanced_SYNTHETIC.csv", "tb": "northgate_tb_SYNTHETIC.csv"}},
            "variants": {"main": main, "incomplete": incomplete, "unbalanced": unbalanced}}


README = """# Journal testing validation pack (SYNTHETIC)

Northgate Trading Ltd is a made-up company: every name, number and amount here is fictitious.
Made by scripts/make_validation_pack.py (deterministic; the same files come out every time).

Period: 2025-04-01 to 2026-03-31, GBP, jurisdiction UK. Use the default parameters plus a large-amount threshold of 50,000.

Files
- northgate_gl_SYNTHETIC.csv, northgate_tb_SYNTHETIC.csv: the main pack. 661 journals; the trial balance rebuilt from them ties.
- northgate_gl_incomplete_SYNTHETIC.csv: the main journals without the two lines of JNL-0005. Completeness fails on accounts 6000 (+2,405.55) and 2300 (-2,405.55).
- northgate_gl_unbalanced_SYNTHETIC.csv: JNL-0007's credit is 2,407.71 instead of 2,407.77. Completeness fails (one unbalanced journal, account 2300 -0.06).
- expected_results.json: what each test must flag. 19 journals are planted; the rest is background that no test flags.

Planted journals and the tests that should flag them
- JT01 none in the main pack. JT02 JNL-0013 (Saturday). JT03 JNL-0014 (25 December). JT04 JNL-0015 (5,000.00).
- JT05 JNL-0016, JNL-0017 (last 5 days). JT06 JNL-0017 (entered 2026-04-14). JT07 JNL-0018 (entered 78 days late).
- JT08 PI-0151 (document dated 103 days before posting). JT09 JNL-0019, JNL-0020 (user tmorgan). JT10 JNL-0019, JNL-0021.
- JT11 JNL-0020, JNL-0022. JT12 JNL-0019, JNL-0020, JNL-0023, JNL-0025. JT13 PI-0152 and PI-0153 (duplicates).
- JT14 JNL-0024 ("adj"). JT15 JNL-0025 (suspense). JT16 SI-0183 is missing. JT17 SI-0181 (61,523.46). JT18 not applicable (no voucher flags in a file).

In Entryloc: Audit mode, Try with sample data, then Check against expected results. Or upload the files yourself with the same settings.
Please run your own firm's check as well: compare the working paper with the figures here.
"""


def generate(out: Path) -> dict[str, str]:
    out = Path(out)
    out.mkdir(parents=True, exist_ok=True)
    journals = build_journals()
    main_gl = gl_csv(journals)
    without_5 = [j for j in journals if j.id != "JNL-0005"]
    files = {
        "README.md": README,
        "northgate_gl_SYNTHETIC.csv": main_gl,
        "northgate_tb_SYNTHETIC.csv": tb_csv(journals),
        "northgate_gl_incomplete_SYNTHETIC.csv": gl_csv(without_5),
        "northgate_gl_unbalanced_SYNTHETIC.csv": gl_csv(journals, unbalance_jnl7=True),
        "expected_results.json": json.dumps(expected(journals), indent=2, sort_keys=True, ensure_ascii=False) + "\n",
    }
    hashes = {}
    for name, text in files.items():
        data = text.encode("utf-8")
        (out / name).write_bytes(data)
        hashes[name] = hashlib.sha256(data).hexdigest()
    return hashes


if __name__ == "__main__":
    target = Path(sys.argv[1]) if len(sys.argv) > 1 else Path(__file__).resolve().parents[1] / "src" / "ca_ai" / "samples" / "journal_testing"
    for name, digest in generate(target).items():
        print(f"{digest}  {name}")
