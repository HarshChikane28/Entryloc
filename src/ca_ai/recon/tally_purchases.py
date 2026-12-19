"""The purchase register from TallyPrime's Day Book, read-only (built, but switched off like the Tally audit source until a
probe passes on a test company). Purchase and Debit Note vouchers only; a Debit Note is the supplier's credit note (CRN).

PROBE: the field names (PARTYGSTIN, REFERENCE, REFERENCEDATE, GSTDUTYHEAD) are the ones the Tally XML uses; they have not been
checked against a real company yet. Only named fields are fetched, with no period on the ledger request.
"""
from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from datetime import date
from decimal import Decimal

from ..journals.model import MAX_LISTED_REJECTED
from ..journals.sources.guards import ReadOnlyTally
from ..journals.sources.tally_reader import (NON_ACCOUNTING, RESERVED_BASE, _collection, _date, _n, _t, daybook_request,
                                             month_chunks)
from ..money import parse_amount_checked
from ..tally import TallyError, sanitize
from .gst_match import ZERO, GstDoc
from .purchase_register import RegisterRead

TAX_NAME = re.compile(r"\b(igst|cgst|sgst|utgst|cess)\b", re.I)
ROUND_OFF = re.compile(r"round\s*-?\s*off", re.I)
HEAD_TO_FIELD = {"integrated tax": "igst", "central tax": "cgst", "state tax": "sgst", "ut tax": "sgst", "cess": "cess"}
GSTIN = re.compile(r"[0-9]{2}[A-Z0-9]{13}")


def _parse(tally: ReadOnlyTally, xml: str, what: str) -> ET.Element:
    try:
        return ET.fromstring(sanitize(tally.send(xml)))
    except ET.ParseError as e:
        raise TallyError(f"can't read Tally's {what}: {e}") from None


def read_purchases(tally: ReadOnlyTally, company: str, start: date, end: date) -> RegisterRead:
    out = RegisterRead([])
    ledgers = _parse(tally, _collection("CaAiRcLedgers", "Ledger", "NAME, PARENT, PARTYGSTIN, GSTDUTYHEAD", company), "ledgers")
    head: dict[str, str] = {}
    gstin: dict[str, str] = {}
    for led in ledgers.iter("LEDGER"):
        name = _n(led.get("NAME") or led.findtext("NAME") or "")
        if not name:
            continue
        h = " ".join((led.findtext("GSTDUTYHEAD") or "").split()).casefold()
        if h in HEAD_TO_FIELD:
            head[name] = HEAD_TO_FIELD[h]
        g = "".join((led.findtext("PARTYGSTIN") or "").split()).upper()
        if g:
            gstin[name] = g
    vtypes = _parse(tally, _collection("CaAiRcVchTypes", "VoucherType", "NAME, PARENT", company), "voucher types")
    parents = {_n(v.get("NAME") or v.findtext("NAME") or ""): (v.findtext("PARENT") or "").strip() for v in vtypes.iter("VOUCHERTYPE")}

    def base(name: str) -> str | None:
        seen, t = set(), name
        while t and _n(t) not in seen:
            seen.add(_n(t))
            if _n(t) in NON_ACCOUNTING:
                return None
            if _n(t) in RESERVED_BASE:
                return RESERVED_BASE[_n(t)]
            t = parents.get(_n(t), "")
        return None
    for frm, to in month_chunks(start, end):
        root = _parse(tally, daybook_request(company, frm, to), f"Day Book for {frm:%B %Y}")
        for v in root.iter("VOUCHER"):
            vtype = _t(v, "VOUCHERTYPENAME") or " ".join((v.get("VCHTYPE") or "").split())
            b = base(vtype)
            if b not in ("purchase", "debit_note"):
                continue
            if (v.findtext("ISCANCELLED") or "").strip().casefold() == "yes" or (v.findtext("ISOPTIONAL") or "").strip().casefold() == "yes":
                continue
            vno, posted = _t(v, "VOUCHERNUMBER"), _date(v.findtext("DATE") or "")
            label = f"{vtype} {vno}".strip()
            party = _t(v, "PARTYLEDGERNAME")
            sign = -1 if b == "debit_note" else 1
            vals = dict(taxable=ZERO, igst=ZERO, cgst=ZERO, sgst=ZERO, cess=ZERO)
            value = ZERO
            try:
                for e in v.findall("ALLLEDGERENTRIES.LIST") or v.findall("LEDGERENTRIES.LIST"):
                    name = _t(e, "LEDGERNAME")
                    raw = (e.findtext("AMOUNT") or "").strip()
                    dp = -(parse_amount_checked(raw)[0] if raw else ZERO)  # debit-positive
                    key = _n(name)
                    if key == _n(party):
                        value = -dp * sign
                    elif key in head or TAX_NAME.search(name):
                        field = head.get(key) or TAX_NAME.search(name).group(1).lower().replace("utgst", "sgst")
                        vals[field] += dp * sign
                    elif not ROUND_OFF.search(name):
                        vals["taxable"] += dp * sign
            except ValueError as err:
                out.rejected_total += 1
                if len(out.rejected) < MAX_LISTED_REJECTED:
                    out.rejected.append(f"{label}: {err}")
                continue
            ref = _t(v, "REFERENCE")
            g = "".join((_t(v, "PARTYGSTIN")).split()).upper() or gstin.get(_n(party), "")
            flags = () if ref else ("no_supplier_invoice_number",)
            d = _date(v.findtext("REFERENCEDATE") or "") or posted
            out.docs.append(GstDoc("books", f"masterid {_t(v, 'MASTERID') or label}", g, party, "CRN" if b == "debit_note" else "INV",
                                   ref or vno, d, **vals, value=value, period=posted.strftime("%Y-%m") if posted else "",
                                   voucher_no=vno, voucher_date=posted, voucher_type=vtype, flags=flags))
            if not g:
                out.problems.append(f"{label}: no supplier GSTIN on the voucher or the party ledger")
    return out
