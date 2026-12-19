"""UK VAT: check a VAT return's nine boxes against the ledger, in code (standard invoice basis only).

The ledger is an audit-mode `Dataset` (QuickBooks, or an uploaded general ledger). Nothing is posted anywhere.
"""
from __future__ import annotations

import csv
import io
import json
import re
from dataclasses import dataclass, field
from decimal import ROUND_FLOOR, Decimal

from ..journals.model import Dataset, Journal
from ..money import parse_amount_checked

ZERO = Decimal("0.00")
BOX_TEXT = {
    1: "VAT due on sales and other outputs", 2: "VAT due on acquisitions from the EU (Northern Ireland)",
    3: "Total VAT due (box 1 + box 2)", 4: "VAT reclaimed on purchases and other inputs",
    5: "Net VAT to pay or reclaim (box 3 − box 4)", 6: "Total value of sales and other outputs, excluding VAT",
    7: "Total value of purchases and other inputs, excluding VAT", 8: "Total value of supplies to the EU, excluding VAT",
    9: "Total value of acquisitions from the EU, excluding VAT"}
MTD = {"vatDueSales": 1, "vatDueAcquisitions": 2, "totalVatDue": 3, "vatReclaimedCurrPeriod": 4, "netVatDue": 5,
       "totalValueSalesExVAT": 6, "totalValuePurchasesExVAT": 7, "totalValueGoodsSuppliedExVAT": 8,
       "totalAcquisitionsExVAT": 9}
NOT_COMPARED = (2, 8, 9)
INFORMATIONAL = (6, 7)


SCHEME_NOTE = ("This check is for the standard (invoice-basis) VAT scheme only. A cash accounting or flat rate scheme return is "
               "not worked out the same way, so a difference there may not be an error.")
_BOX_KEY = re.compile(r"box\s*([0-9]{1,2})", re.I)
_VAT_WORD = re.compile(r"(?<![a-z0-9])vat(?![a-z0-9])", re.I)
_INVENTORY = re.compile(r"(?<![a-z0-9])(stock|inventory|cogs|cost of (goods )?sold|cost of sales)(?![a-z0-9])", re.I)


class VatError(ValueError):
    """The VAT boxes can't be read; the message is for the user."""


@dataclass
class VatReturn:
    boxes: dict[int, Decimal]
    problems: list[str] = field(default_factory=list)


def _amount(v, box: int) -> Decimal:
    try:
        return parse_amount_checked(v)[0]
    except ValueError:
        raise VatError(f"box {box} isn't a number: {str(v)[:40]!r}") from None


def parse_boxes(source) -> VatReturn:
    """From a dict ({"box1": ...} or MTD field names), JSON text, or CSV text/bytes with the columns box,value."""
    if isinstance(source, (bytes, bytearray)):
        source = bytes(source).decode("utf-8-sig", "replace")
    if isinstance(source, str):
        text = source.strip()
        if text.startswith("{"):
            try:
                source = json.loads(text, parse_float=Decimal, parse_int=Decimal)
            except (ValueError, RecursionError):
                raise VatError("the boxes aren't valid JSON") from None
        else:
            pairs = []
            for r in csv.reader(io.StringIO(text)):
                label = r[0].strip().replace(" ", "") if r else ""
                if len(r) >= 2 and re.fullmatch(r"(?:box)?[0-9]{1,2}", label, re.I):
                    pairs.append((f"box{label[3:] if label[:3].lower() == 'box' else label}", r[1]))
            if not pairs:
                raise VatError("the boxes file needs rows of box,value (for example 1,3405.00)")
            source = pairs
    if isinstance(source, dict):
        pairs = list(source.items())
    elif isinstance(source, list) and source and all(isinstance(p, tuple) and len(p) == 2 for p in source):
        pairs = source
    else:
        raise VatError("the boxes must be an object of box1..box9")
    boxes: dict[int, Decimal] = {}
    twice: list[int] = []
    for k, v in pairs:
        key = str(k).strip()
        m = _BOX_KEY.fullmatch(key)
        n = MTD.get(key) or (int(m.group(1)) if m and key.lower().startswith("box") else None)
        if n is None or not 1 <= n <= 9:
            continue
        if v is None or (isinstance(v, str) and not v.strip()):
            continue  # a blank box counts as not given
        if n in boxes and n not in twice:
            twice.append(n)
        boxes[n] = _amount(v, n)
    missing = [n for n in range(1, 10) if n not in boxes]
    if len(missing) == 9:
        raise VatError("no VAT boxes were found: use box1..box9, or HMRC's field names such as vatDueSales")
    out = VatReturn({n: boxes.get(n, ZERO) for n in range(1, 10)})
    for n in twice:
        out.problems.append(f"box {n} is given twice; the last value ({boxes[n]:.2f}) is used. Check which is right.")
    if missing:
        out.problems.append(f"box {', '.join(map(str, missing))} not given; taken as 0.00")
    for n in range(6, 10):
        if out.boxes[n] != out.boxes[n].to_integral_value():
            out.problems.append(f"box {n} should be whole pounds, but is {out.boxes[n]}")
    return out


def arithmetic_checks(r: VatReturn) -> list[dict]:
    b = r.boxes
    checks = []

    def add(name: str, ok: bool, text: str):
        checks.append({"check": name, "ok": ok, "message": "" if ok else text})
    add("Box 3 = Box 1 + Box 2", b[3] == b[1] + b[2], f"Box 3 should be Box 1 + Box 2 = {b[1] + b[2]:.2f}")
    add("Box 5 = |Box 3 − Box 4|", b[5] == abs(b[3] - b[4]), f"Box 5 should be the difference between box 3 and box 4 = {abs(b[3] - b[4]):.2f}")
    whole = [n for n in range(6, 10) if b[n] != b[n].to_integral_value()]
    add("Boxes 6 to 9 are whole pounds", not whole, f"box {', '.join(map(str, whole))} has pence")
    neg = [n for n in range(1, 10) if b[n] < 0 and n not in (1, 4)]
    add("No negative boxes except adjustments to box 1 and 4", not neg, f"box {', '.join(map(str, neg))} is negative")
    flagged = [n for n in (1, 4) if b[n] < 0]
    if flagged:
        checks.append({"check": "Negative adjustment in box 1 or 4", "ok": True, "message": f"box {', '.join(map(str, flagged))} is negative: an adjustment; check it"})
    return checks


def default_vat_accounts(ds: Dataset) -> list[str]:
    """Accounts that are the VAT control account: a tax-class account, or a liability / suspense account with VAT as a whole
    word in its name (never a substring: Private, Renovations, Innovative)."""
    return sorted(k for k, a in ds.accounts.items()
                  if a.cls == "tax" or (a.cls in ("liability", "suspense") and _VAT_WORD.search(a.name)))


def _journal_class(j: Journal, ds: Dataset, v: set[str]) -> str:
    cls = {ln.account: ds.accounts[ln.account].cls if ln.account in ds.accounts else "other" for ln in j.lines}
    on_v = any(ln.account in v for ln in j.lines)
    has_rev = any(cls[ln.account] == "revenue" and ln.account not in v for ln in j.lines)
    def stock_line(ln) -> bool:
        a = ds.accounts.get(ln.account)
        return a is not None and bool(_INVENTORY.search(a.name) or _INVENTORY.search(a.group or ""))
    cost_lines = [ln for ln in j.lines if cls[ln.account] in ("expense", "asset") and ln.account not in v]
    has_exp = bool(cost_lines)
    has_real_exp = any(not stock_line(ln) for ln in cost_lines)  # the stock / cost-of-sales pair of a sale is not a purchase
    has_pay = any(cls[ln.account] == "payable" for ln in j.lines)
    if on_v and all(ln.account in v or cls[ln.account] == "cash" for ln in j.lines):
        return "settlement"
    if has_rev and has_real_exp and on_v:
        return "mixed"
    if has_rev and not has_real_exp:
        return "sales"
    vat_net_credit = sum((ln.credit - ln.debit for ln in j.lines if ln.account in v), ZERO) > 0
    if on_v and vat_net_credit and not has_rev and not has_pay:
        return "other"  # output VAT without a sales line (an asset sale, say): listed, never netted off box 4
    if (on_v or has_pay) and has_exp and not has_rev:
        return "purchase"
    return "other"


def analyse(ds: Dataset, vat_accounts: list[str] | None = None) -> dict:
    v = set(default_vat_accounts(ds) if vat_accounts is None else vat_accounts)
    figures = {1: ZERO, 4: ZERO, 6: ZERO, 7: ZERO}
    settlements, unclassified, no_vat, vat_lines = [], [], [], []
    for j in sorted(ds.journals, key=lambda j: (j.posting_date, j.key)):
        if j.flags & {"cancelled", "optional"}:
            continue
        kind = _journal_class(j, ds, v)
        cls = lambda ln: ds.accounts[ln.account].cls if ln.account in ds.accounts else "other"  # noqa: E731
        info = {"key": j.key, "number": j.number, "date": j.posting_date.isoformat(), "narration": j.narration[:200],
                "kind": kind, "value": f"{j.value:.2f}"}
        if kind == "other" and any(ln.account in v for ln in j.lines):
            info["reason"] = ("output VAT without a sales line: check (e.g. an asset sale)"
                              if sum((ln.credit - ln.debit for ln in j.lines if ln.account in v), ZERO) > 0
                              else "touches the VAT account but is not a sale, a purchase or a payment: check it")
        for ln in j.lines:
            if ln.account in v:
                vat_lines.append({**info, "account": ds.accounts[ln.account].name if ln.account in ds.accounts else ln.account,
                                  "debit": f"{ln.debit:.2f}", "credit": f"{ln.credit:.2f}"})
        if kind == "settlement":
            settlements.append({**info, "vat_paid": f"{sum((ln.debit - ln.credit for ln in j.lines if ln.account in v), ZERO):.2f}"})
            continue
        figures[6] += sum((ln.credit - ln.debit for ln in j.lines if cls(ln) == "revenue" and ln.account not in v), ZERO)
        if kind == "sales":
            figures[1] += sum((ln.credit - ln.debit for ln in j.lines if ln.account in v), ZERO)
        elif kind == "purchase":
            figures[4] += sum((ln.debit - ln.credit for ln in j.lines if ln.account in v), ZERO)
            figures[7] += sum((ln.debit - ln.credit for ln in j.lines if cls(ln) in ("expense", "asset") and ln.account not in v), ZERO)
        elif kind == "mixed" or (kind == "other" and any(ln.account in v for ln in j.lines)):
            unclassified.append(info)  # a journal that touches the VAT account in some other way is listed, never dropped
        elif any(cls(ln) in ("revenue", "expense") for ln in j.lines) and not any(ln.account in v for ln in j.lines):
            no_vat.append(info)
    return {"vat_accounts": sorted(v), "figures": {k: f"{x:.2f}" for k, x in figures.items()}, "settlements": settlements,
            "unclassified": unclassified, "no_vat": no_vat, "vat_lines": vat_lines}


def compare(r: VatReturn, analysis: dict, tol: Decimal | str = "1.00") -> list[dict]:
    tol = Decimal(str(tol))
    f = {k: Decimal(v) for k, v in analysis["figures"].items()}
    ledger = {1: f[1], 3: f[1], 4: f[4], 5: f[1] - f[4], 6: f[6].to_integral_value(ROUND_FLOOR), 7: f[7].to_integral_value(ROUND_FLOOR)}
    how = {1: "Credits less debits on the VAT accounts, over sales journals", 3: "Box 1 (box 2 is not computed from the ledger)",
           4: "Debits less credits on the VAT accounts, over purchase journals", 5: "Box 3 less box 4 (compared as an amount; negative means a repayment)",
           6: "Credits less debits on revenue accounts, over all journals except VAT settlements, in whole pounds",
           7: "Debits less credits on expense and asset accounts, over purchase journals, in whole pounds"}
    rows = []
    for n in range(1, 10):
        ret = r.boxes[n]
        if n in NOT_COMPARED:
            rows.append({"box": n, "description": BOX_TEXT[n], "return": f"{ret:.2f}", "ledger": None, "difference": None,
                         "status": "not_compared", "how": "Not computed from the ledger in this version"})
            continue
        led = ledger[n]
        cmp_led = abs(led) if n == 5 else led
        diff = ret - cmp_led
        ok = abs(diff) <= tol
        status = "ties" if ok else ("informational" if n in INFORMATIONAL else "differs")
        rows.append({"box": n, "description": BOX_TEXT[n], "return": f"{ret:.2f}", "ledger": f"{led:.2f}", "difference": f"{diff:.2f}",
                     "status": status, "how": how[n] + ("; a difference here is informational, because outside-scope items "
                                                        "legitimately differ" if n in INFORMATIONAL else "")})
    return rows


# ---- a small cache of the ledger, so the VAT accounts can be changed without reading the books again
def dump_ledger(ds: Dataset) -> dict:
    return {"currency": ds.currency, "period": [ds.period_start.isoformat(), ds.period_end.isoformat()],
            "accounts": {k: [a.name, a.code, a.group, a.cls, a.cls_source] for k, a in ds.accounts.items()},
            "journals": [{"key": j.key, "number": j.number, "date": j.posting_date.isoformat(), "narration": j.narration,
                          "flags": sorted(j.flags), "lines": [[ln.line_no, ln.account, f"{ln.debit:.2f}", f"{ln.credit:.2f}"] for ln in j.lines]}
                         for j in ds.journals]}


def load_ledger(d: dict) -> Dataset:
    from datetime import date as _d
    from ..journals.model import Account, Line
    accounts = {k: Account(k, v[0], v[1], v[2], v[3], v[4]) for k, v in d["accounts"].items()}
    journals = [Journal(j["key"], j["number"], "", "", None, _d.fromisoformat(j["date"]), None, None, "", None, None, None,
                        j["narration"], frozenset(j["flags"]),
                        [Line(n, a, Decimal(dr), Decimal(cr)) for n, a, dr, cr in j["lines"]]) for j in d["journals"]]
    return Dataset("file", "", _d.fromisoformat(d["period"][0]), _d.fromisoformat(d["period"][1]), d["currency"], accounts,
                   journals, None, {})
