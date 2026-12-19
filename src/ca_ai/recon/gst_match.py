"""GST matching: the purchase register against GSTR-2B, in code. Pure functions over `GstDoc`; no model, no I/O.

Buckets: MATCHED, AMOUNT_DIFFERS, IN_BOOKS_NOT_IN_2B, IN_2B_NOT_IN_BOOKS, PROBABLE_MATCH, GSTIN_MISMATCH,
DUPLICATE_IN_BOOKS, DUPLICATE_IN_2B. Every document is used at most once, and both sides are sorted before every pass, so
the same inputs always give the same items.
"""
from __future__ import annotations

import re
import unicodedata
from collections import defaultdict
from dataclasses import dataclass, field, replace
from datetime import date
from decimal import Decimal

from .. import gst

ZERO = Decimal("0.00")
HEADS = ("taxable", "igst", "cgst", "sgst", "cess")
TAX_HEADS = ("igst", "cgst", "sgst", "cess")
BUCKETS = ("MATCHED", "AMOUNT_DIFFERS", "IN_BOOKS_NOT_IN_2B", "IN_2B_NOT_IN_BOOKS", "PROBABLE_MATCH", "GSTIN_MISMATCH",
           "DUPLICATE_IN_BOOKS", "DUPLICATE_IN_2B")
BUCKET_MEANING = {
    "MATCHED": "The invoice is in both the books and GSTR-2B and the amounts agree.",
    "AMOUNT_DIFFERS": "The invoice is in both, but at least one amount is different.",
    "IN_BOOKS_NOT_IN_2B": "The invoice is in the books but not in GSTR-2B, so the input tax credit may be at risk.",
    "IN_2B_NOT_IN_BOOKS": "The invoice is in GSTR-2B but not in the books.",
    "PROBABLE_MATCH": "The two records probably describe the same invoice, but the number or date is written differently. "
                      "A person must confirm or reject the pairing.",
    "GSTIN_MISMATCH": "The same invoice number and amounts are under two different supplier GSTINs.",
    "DUPLICATE_IN_BOOKS": "The invoice is recorded more than once in the books; one copy pairs with GSTR-2B.",
    "DUPLICATE_IN_2B": "The invoice appears more than once in GSTR-2B; one copy pairs with the books.",
}
_DASHES = dict.fromkeys(map(ord, "\u2010\u2011\u2012\u2013\u2014\u2015\u2212"), "-")
_FY = re.compile(r"(?<!\d)(?:FY\s*)?((?:20)?\d{2})\s*[-/]\s*((?:20)?\d{2})(?!\d)", re.I)


def _ascii_digits(s: str) -> str:
    """Other scripts' digits (Devanagari, Arabic-Indic, full-width) become ASCII digits, so INV-१ and INV-२ stay different."""
    out = []
    for ch in s:
        if ch.isdigit() and not ch.isascii():
            try:
                ch = str(unicodedata.digit(ch))
            except (TypeError, ValueError):
                pass
        out.append(ch)
    return "".join(out)


def _keep_alnum(text: str) -> str:
    """Letters and digits of any script, upper-cased. Accents on Latin letters are folded (É becomes E, never dropped);
    the vowel signs of other scripts are kept, so two different words never collapse to the same key."""
    out: list[str] = []
    for ch in unicodedata.normalize("NFKD", text).upper():
        if ch.isalnum():
            out.append(ch)
        elif unicodedata.category(ch).startswith("M") and out and not out[-1].isascii():
            out.append(ch)
    return "".join(out)


def norm_strict(n: str | None) -> str:
    return _keep_alnum(_ascii_digits((n or "").translate(_DASHES)))


def norm_loose(n: str | None) -> str:
    """Like norm_strict, but a financial-year part such as 2025-26 is dropped and leading zeros removed. A number that is
    nothing but a year part has an empty loose form, which never matches."""
    s = _ascii_digits((n or "").translate(_DASHES)).upper()
    s = _FY.sub(lambda m: "" if (int(m.group(2)[-2:]) - int(m.group(1)[-2:])) % 100 == 1 else m.group(0), s)
    s = _keep_alnum(s)
    return re.sub(r"\d+", lambda m: m.group(0).lstrip("0") or "0", s)


@dataclass
class GstDoc:
    side: str                       # "books" | "2b"
    ref: str
    supplier_gstin: str
    supplier_name: str = ""
    doc_type: str = "INV"           # INV | CRN | DBN
    number: str = ""
    date: date | None = None
    taxable: Decimal = ZERO
    igst: Decimal = ZERO
    cgst: Decimal = ZERO
    sgst: Decimal = ZERO
    cess: Decimal = ZERO
    value: Decimal = ZERO
    pos: str = ""
    reverse_charge: bool = False
    itc_available: str | None = None
    itc_reason: str = ""
    period: str = ""
    voucher_no: str = ""
    voucher_date: date | None = None
    voucher_type: str = ""
    flags: tuple[str, ...] = ()
    gstin_valid: bool = field(default=False)
    number_strict: str = ""
    number_loose: str = ""

    def __post_init__(self):
        self.supplier_gstin = "".join((self.supplier_gstin or "").split()).upper()
        self.gstin_valid = bool(self.supplier_gstin) and gst.check_gstin(self.supplier_gstin).valid
        self.number_strict = norm_strict(self.number)
        self.number_loose = norm_loose(self.number)

    @property
    def tax(self) -> Decimal:
        return self.igst + self.cgst + self.sgst + self.cess

    def to_json(self) -> dict:
        d = {"side": self.side, "ref": self.ref, "supplier_gstin": self.supplier_gstin, "gstin_valid": self.gstin_valid,
             "supplier_name": self.supplier_name, "doc_type": self.doc_type, "number": self.number,
             "date": self.date.isoformat() if self.date else None, "pos": self.pos, "reverse_charge": self.reverse_charge,
             "itc_available": self.itc_available, "itc_reason": self.itc_reason, "period": self.period,
             "voucher_no": self.voucher_no, "voucher_date": self.voucher_date.isoformat() if self.voucher_date else None,
             "voucher_type": self.voucher_type, "doc_flags": list(self.flags)}
        for k in (*HEADS, "value"):
            d[k] = f"{getattr(self, k):.2f}"
        return d


@dataclass
class Item:
    bucket: str
    books: GstDoc | None = None
    other: GstDoc | None = None        # the GSTR-2B document
    diffs: dict[str, str] = field(default_factory=dict)   # books minus 2B, per head
    flags: list[str] = field(default_factory=list)
    reason: str = ""
    itc_at_risk: Decimal = ZERO
    note: str = ""

    def to_json(self) -> dict:
        return {"bucket": self.bucket, "books": self.books.to_json() if self.books else None,
                "other": self.other.to_json() if self.other else None, "diffs": self.diffs, "flags": sorted(set(self.flags)),
                "reason": self.reason, "itc_at_risk": f"{self.itc_at_risk:.2f}"}


def _key(d: GstDoc):
    return (d.supplier_gstin, d.doc_type, d.number_strict, d.date or date.min, d.value, d.ref)


def _agree(a: GstDoc, b: GstDoc, tol: Decimal) -> bool:
    return all(abs(getattr(a, h) - getattr(b, h)) <= tol for h in HEADS)


def _diffs(a: GstDoc, b: GstDoc) -> dict[str, str]:
    return {h: f"{getattr(a, h) - getattr(b, h):.2f}" for h in HEADS if getattr(a, h) != getattr(b, h)}


def _days(a: GstDoc, b: GstDoc) -> int | None:
    return None if a.date is None or b.date is None else abs((a.date - b.date).days)


def _pair_item(b: GstDoc, t: GstDoc, tol: Decimal) -> Item:
    if _agree(b, t, tol):
        item = Item("MATCHED", b, t, _diffs(b, t))
        if b.date != t.date:
            item.flags.append("date_differs")
        if any(0 < abs(getattr(b, h) - getattr(t, h)) <= tol for h in HEADS):
            item.flags.append("rounding")
        return item
    return Item("AMOUNT_DIFFERS", b, t, _diffs(b, t))


def _pick(b_list: list[GstDoc], t: GstDoc, tol: Decimal) -> GstDoc | None:
    ok = [b for b in b_list if _agree(b, t, tol)]
    if not ok:
        return None
    return min(ok, key=lambda b: (b.voucher_date or date.max, b.voucher_no, _key(b)))


def match(books: list[GstDoc], twob: list[GstDoc], tol: Decimal | str = "1.00", client_gstin: str = "",
          return_period_end: date | None = None) -> list[Item]:
    tol = Decimal(str(tol))
    B = sorted(books, key=_key)
    T = sorted(twob, key=_key)
    items: list[Item] = []
    used_b: set[int] = set()
    used_t: set[int] = set()
    # ---- pass 1: the exact key (supplier GSTIN, document type, strict number)
    gb: dict[tuple, list[int]] = defaultdict(list)
    gt: dict[tuple, list[int]] = defaultdict(list)
    for i, d in enumerate(B):
        if d.number_strict and "no_supplier_invoice_number" not in d.flags:
            gb[(d.supplier_gstin, d.doc_type, d.number_strict)].append(i)
    for i, d in enumerate(T):
        if d.number_strict:
            gt[(d.supplier_gstin, d.doc_type, d.number_strict)].append(i)
    for key in sorted(set(gb) & set(gt)):
        bl, tl = list(gb[key]), list(gt[key])
        pairs: list[tuple[int, int]] = []
        for ti in list(tl):
            bi = _pick([B[x] for x in bl], T[ti], tol)
            if bi is not None:
                idx = next(x for x in bl if B[x] is bi)
                pairs.append((idx, ti))
                bl.remove(idx)
                tl.remove(ti)
        if not pairs and bl and tl:
            pairs.append((bl.pop(0), tl.pop(0)))  # nothing agrees: the first of each, as an amount difference
        for bi, ti in pairs:
            items.append(_pair_item(B[bi], T[ti], tol))
            used_b.add(bi)
            used_t.add(ti)
        for bi in bl:
            items.append(Item("DUPLICATE_IN_BOOKS", B[bi], None, reason="the same invoice is already paired with GSTR-2B"))
            used_b.add(bi)
        for ti in tl:
            items.append(Item("DUPLICATE_IN_2B", None, T[ti], reason="the same invoice is already paired with the books"))
            used_t.add(ti)

    def free(side: list[GstDoc], used: set[int]):
        return [i for i in range(len(side)) if i not in used]

    # ---- pass 2: probable, the number written differently (loose form)
    lb: dict[tuple, list[int]] = defaultdict(list)
    lt: dict[tuple, list[int]] = defaultdict(list)
    for i in free(B, used_b):
        if B[i].number_loose and "no_supplier_invoice_number" not in B[i].flags:
            lb[(B[i].supplier_gstin, B[i].doc_type, B[i].number_loose)].append(i)
    for i in free(T, used_t):
        if T[i].number_loose:
            lt[(T[i].supplier_gstin, T[i].doc_type, T[i].number_loose)].append(i)
    for key in sorted(set(lb) & set(lt)):
        if len(lb[key]) == 1 and len(lt[key]) == 1:
            bi, ti = lb[key][0], lt[key][0]
            if _agree(B[bi], T[ti], tol):
                items.append(Item("PROBABLE_MATCH", B[bi], T[ti], _diffs(B[bi], T[ti]), reason="number_format"))
                used_b.add(bi)
                used_t.add(ti)

    # ---- pass 3: the same number and amounts under a different GSTIN
    cand_b: dict[int, list[int]] = defaultdict(list)
    cand_t: dict[int, list[int]] = defaultdict(list)
    by_number: dict[tuple, list[int]] = defaultdict(list)
    for ti in free(T, used_t):
        if T[ti].number_strict:
            by_number[(T[ti].doc_type, T[ti].number_strict)].append(ti)
    for bi in free(B, used_b):
        b = B[bi]
        if not b.number_strict:
            continue
        for ti in by_number.get((b.doc_type, b.number_strict), ()):
            t = T[ti]
            if t.supplier_gstin != b.supplier_gstin and _agree(b, t, tol) and (_days(b, t) is not None and _days(b, t) <= 3):
                cand_b[bi].append(ti)
                cand_t[ti].append(bi)
    extra_flags_b: dict[int, str] = {}
    extra_flags_t: dict[int, str] = {}
    for bi in sorted(cand_b):
        ts = cand_b[bi]
        if len(ts) == 1 and len(cand_t[ts[0]]) == 1:
            b, t = B[bi], T[ts[0]]
            it = Item("GSTIN_MISMATCH", b, t, _diffs(b, t))
            it.flags.append("same_pan" if b.supplier_gstin[2:12] == t.supplier_gstin[2:12] else "different_pan")
            items.append(it)
            used_b.add(bi)
            used_t.add(ts[0])
        else:
            extra_flags_b[bi] = "gstin_candidates"
            for ti in ts:
                extra_flags_t[ti] = "gstin_candidates"

    # ---- pass 4: probable, same GSTIN and exactly the same amounts, number differs
    c4b: dict[int, list[int]] = defaultdict(list)
    c4t: dict[int, list[int]] = defaultdict(list)
    by_amounts: dict[tuple, list[int]] = defaultdict(list)
    for ti in free(T, used_t):
        t = T[ti]
        by_amounts[(t.supplier_gstin, t.doc_type, tuple(getattr(t, h) for h in HEADS))].append(ti)
    for bi in free(B, used_b):
        b = B[bi]
        for ti in by_amounts.get((b.supplier_gstin, b.doc_type, tuple(getattr(b, h) for h in HEADS)), ()):
            if _days(b, T[ti]) is not None and _days(b, T[ti]) <= 7:
                c4b[bi].append(ti)
                c4t[ti].append(bi)
    for bi in sorted(c4b):
        ts = c4b[bi]
        if len(ts) == 1 and len(c4t[ts[0]]) == 1:
            items.append(Item("PROBABLE_MATCH", B[bi], T[ts[0]], _diffs(B[bi], T[ts[0]]), reason="same_amounts_number_differs"))
            used_b.add(bi)
            used_t.add(ts[0])

    # ---- leftovers
    for bi in free(B, used_b):
        it = Item("IN_BOOKS_NOT_IN_2B", B[bi], None)
        if bi in extra_flags_b:
            it.flags.append(extra_flags_b[bi])
        items.append(it)
    for ti in free(T, used_t):
        it = Item("IN_2B_NOT_IN_BOOKS", None, T[ti])
        if ti in extra_flags_t:
            it.flags.append(extra_flags_t[ti])
        items.append(it)

    client_state = (client_gstin or "")[:2]
    for it in items:
        _flag(it, client_state, return_period_end)
        it.itc_at_risk = _at_risk(it)
    order = {b: i for i, b in enumerate(BUCKETS)}

    def sort_key(it: Item):
        d = it.books or it.other
        return (order[it.bucket], d.supplier_gstin, d.doc_type, d.number_strict, d.date or date.min, d.ref)
    items.sort(key=sort_key)
    return items


def _flag(it: Item, client_state: str, period_end: date | None) -> None:
    b, t = it.books, it.other
    if b is not None:
        if not b.gstin_valid:
            it.flags.append("invalid_gstin")
        if "no_supplier_invoice_number" in b.flags:
            it.flags.append("no_supplier_invoice_number")
        if period_end and b.date and b.date > period_end:
            it.flags.append("outside_return_period")
    if t is not None and (t.itc_available or "").upper() == "N":
        it.flags.append("itc_not_available_in_2b")
    if any(d is not None and d.reverse_charge for d in (b, t)):
        it.flags.append("reverse_charge")
    d = b or t
    if (d.cgst or d.sgst) and d.igst:
        it.flags.append("both_igst_and_cgst")
    state = d.pos[:2] if d.pos else client_state
    if state and d.supplier_gstin[:2].isdigit():
        intra = d.supplier_gstin[:2] == state
        if ((d.cgst or d.sgst) and not intra) or (d.igst and intra):
            it.flags.append("tax_type_vs_state")


def _at_risk(it: Item) -> Decimal:
    b, t = it.books, it.other
    if b is None or b.doc_type == "CRN":
        return ZERO
    if it.bucket in ("IN_BOOKS_NOT_IN_2B", "DUPLICATE_IN_BOOKS", "GSTIN_MISMATCH"):
        return b.tax
    if it.bucket == "AMOUNT_DIFFERS" and t is not None:
        return max(ZERO, b.tax - t.tax)
    return ZERO


def decide(item: Item, decision: str) -> list[Item]:
    """A person's decision on a probable match: confirm → MATCHED, reject → the pair is split into two leftovers."""
    if item.bucket != "PROBABLE_MATCH":
        raise ValueError("only a probable match can be confirmed or rejected")
    if decision == "confirm":
        return [replace(item, bucket="MATCHED", flags=[*item.flags, "confirmed_by_user"])]
    if decision == "reject":
        return [Item("IN_BOOKS_NOT_IN_2B", item.books, None, flags=[f for f in item.flags if f != "rounding"]),
                Item("IN_2B_NOT_IN_BOOKS", None, item.other)]
    raise ValueError("decision must be confirm or reject")


def summarise(items: list[Item]) -> dict:
    return summarise_rows([i.to_json() for i in items])


def summarise_rows(rows: list[dict]) -> dict:
    """Per bucket: counts and amounts on each side; and the ITC totals. Works on the stored JSON, so it can be recomputed
    after a person's decision."""
    def side(r, which):
        return r.get(which)

    def tax(doc):
        return sum((Decimal(doc[h]) for h in TAX_HEADS), ZERO)

    def signed(doc, v):
        return -v if doc["doc_type"] == "CRN" else v
    buckets = {}
    for name in BUCKETS:
        sel = [r for r in rows if r["bucket"] == name]
        row = {"count": len(sel)}
        for label, which in (("books", "books"), ("2b", "other")):
            for h in HEADS:
                row[f"{label}_{h}"] = f"{sum((Decimal(r[which][h]) for r in sel if r.get(which)), ZERO):.2f}"
        row["itc_at_risk"] = f"{sum((Decimal(r['itc_at_risk']) for r in sel), ZERO):.2f}"
        buckets[name] = row
    itc_2b = sum((signed(r['other'], tax(r['other'])) for r in rows
                  if side(r, 'other') and (r['other'].get('itc_available') or 'Y').upper() == 'Y'), ZERO)
    itc_books = sum((signed(r['books'], tax(r['books'])) for r in rows if side(r, 'books')), ZERO)
    at_risk = sum((Decimal(r['itc_at_risk']) for r in rows), ZERO)
    pending = sum((tax(r['books']) for r in rows if r['bucket'] == 'PROBABLE_MATCH' and side(r, 'books')), ZERO)
    return {"buckets": buckets, "itc_per_2b": f"{itc_2b:.2f}", "itc_per_books": f"{itc_books:.2f}",
            "itc_difference": f"{itc_books - itc_2b:.2f}", "itc_at_risk": f"{at_risk:.2f}",
            "itc_pending_review": f"{pending:.2f}"}
