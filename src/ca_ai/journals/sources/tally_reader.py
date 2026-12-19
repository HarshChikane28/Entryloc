"""Read the journals, accounts and trial balance of a TallyPrime company, read-only.

Vouchers come from the Day Book, one calendar month per request (a Voucher collection only sees the current financial
year, and an all-fields ledger export once froze TallyPrime, so only named fields are fetched). Tally writes a debit as
a negative AMOUNT. The assumptions marked PROBE are checked by scripts/probe_tally_audit.py on a test company.

Balances are never asked of TallyPrime through a period-bounded Ledger collection fetching CLOSINGBALANCE: that request
made TallyPrime stop answering (probe of 2026-12-18). Ledger names and groups are read without a period, and the
opening and closing balances come from the built-in Trial Balance report exported once for the period (the same kind
of date-bounded report the bench uses), which is also independent of the Day Book, so the completeness check means
something. If the report can't be read the run fails with a clear message and a trial balance file can be uploaded.
"""
from __future__ import annotations

import xml.etree.ElementTree as ET
from calendar import monthrange
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Callable
from xml.sax.saxutils import escape

from ...money import parse_amount_checked
from ...tally import TallyError, sanitize
from ..model import (MAX_LISTED_REJECTED, ZERO, Account, Dataset, Journal, JournalFileError, Line, TBRow, fy_start_for,
                     presence_capability, sort_journals)
from .guards import ReadOnlyTally
from .ledger_file import norm_name

PRIMARY_CLASS = {
    "bank accounts": "cash", "bank od a/c": "cash", "bank occ a/c": "cash", "cash-in-hand": "cash",
    "sundry debtors": "receivable", "sundry creditors": "payable",
    "sales accounts": "revenue", "direct incomes": "revenue", "indirect incomes": "revenue",
    "purchase accounts": "expense", "direct expenses": "expense", "indirect expenses": "expense",
    "duties & taxes": "tax", "suspense a/c": "suspense", "capital account": "equity", "reserves & surplus": "equity",
    "loans (liability)": "liability", "secured loans": "liability", "unsecured loans": "liability",
    "current liabilities": "liability", "provisions": "liability",
    "fixed assets": "asset", "investments": "asset", "current assets": "asset", "deposits (asset)": "asset",
    "loans & advances (asset)": "asset", "stock-in-hand": "asset", "misc. expenses (asset)": "asset",
}
RESERVED_BASE = {"journal": "journal", "reversing journal": "journal", "sales": "sales", "purchase": "purchase",
                 "receipt": "receipt", "payment": "payment", "contra": "contra", "credit note": "credit_note",
                 "debit note": "debit_note", "payroll": "journal"}
NON_ACCOUNTING = {"memorandum", "sales order", "purchase order", "receipt note", "delivery note", "physical stock",
                  "stock journal", "attendance", "rejections in", "rejections out", "rejection in", "rejection out",
                  "job work in order", "job work out order", "material in", "material out", "job work in",
                  "job work out", "manufacturing journal", "stock transfer", "reversing journal off"}
RETAINED = "profit & loss a/c"


def _n(text: str) -> str:
    return " ".join((text or "").split()).casefold()


def _t(el: ET.Element, tag: str) -> str:
    return " ".join((el.findtext(tag) or "").split()) if el.find(tag) is not None else ""


def _yes(el: ET.Element, tag: str) -> bool:
    return (el.findtext(tag) or "").strip().casefold() == "yes"


def _date(text: str) -> date | None:
    text = "".join((text or "").split())
    try:
        return datetime.strptime(text, "%Y%m%d").date()
    except ValueError:
        return None


def month_chunks(start: date, end: date) -> list[tuple[date, date]]:
    out, cur = [], start
    while cur <= end:
        last = date(cur.year, cur.month, monthrange(cur.year, cur.month)[1])
        out.append((cur, min(last, end)))
        cur = last + timedelta(days=1)
    return out


def _collection(ident: str, type_: str, fetch: str, company: str | None = None, frm: date | None = None,
                to: date | None = None) -> str:
    st = ""
    if company is not None:
        st += f"<SVCURRENTCOMPANY>{escape(company)}</SVCURRENTCOMPANY>"
    if frm is not None:
        st += f"<SVFROMDATE>{frm:%Y%m%d}</SVFROMDATE>"
    if to is not None:
        st += f"<SVTODATE>{to:%Y%m%d}</SVTODATE>"
    return ("<ENVELOPE><HEADER><VERSION>1</VERSION><TALLYREQUEST>Export</TALLYREQUEST><TYPE>Collection</TYPE>"
            f"<ID>{ident}</ID></HEADER><BODY><DESC><STATICVARIABLES>{st}<SVEXPORTFORMAT>$$SysName:XML</SVEXPORTFORMAT>"
            f"</STATICVARIABLES><TDL><TDLMESSAGE><COLLECTION NAME=\"{ident}\" ISMODIFY=\"No\"><TYPE>{type_}</TYPE>"
            f"<FETCH>{fetch}</FETCH></COLLECTION></TDLMESSAGE></TDL></DESC></BODY></ENVELOPE>")


def daybook_request(company: str, frm: date, to: date) -> str:
    return ("<ENVELOPE><HEADER><TALLYREQUEST>Export Data</TALLYREQUEST></HEADER><BODY><EXPORTDATA><REQUESTDESC>"
            f"<REPORTNAME>Day Book</REPORTNAME><STATICVARIABLES><SVCURRENTCOMPANY>{escape(company)}</SVCURRENTCOMPANY>"
            f"<SVFROMDATE>{frm:%Y%m%d}</SVFROMDATE><SVTODATE>{to:%Y%m%d}</SVTODATE>"
            "<SVEXPORTFORMAT>$$SysName:XML</SVEXPORTFORMAT></STATICVARIABLES></REQUESTDESC></EXPORTDATA></BODY></ENVELOPE>")


def trial_balance_request(company: str, frm: date, to: date) -> str:
    return ("<ENVELOPE><HEADER><TALLYREQUEST>Export Data</TALLYREQUEST></HEADER><BODY><EXPORTDATA><REQUESTDESC>"
            f"<REPORTNAME>Trial Balance</REPORTNAME><STATICVARIABLES><SVCURRENTCOMPANY>{escape(company)}</SVCURRENTCOMPANY>"
            f"<SVFROMDATE>{frm:%Y%m%d}</SVFROMDATE><SVTODATE>{to:%Y%m%d}</SVTODATE><EXPLODEFLAG>Yes</EXPLODEFLAG>"
            "<ISCONDENSED>No</ISCONDENSED><DSPSHOWOPENING>Yes</DSPSHOWOPENING><SHOWOPENINGBALANCE>Yes</SHOWOPENINGBALANCE>"
            "<SVEXPORTFORMAT>$$SysName:XML</SVEXPORTFORMAT></STATICVARIABLES></REQUESTDESC></EXPORTDATA></BODY></ENVELOPE>")


class TallyJournalReader:
    def __init__(self, tally: ReadOnlyTally, company: str, period_start: date, period_end: date, tz: str,
                 currency: str = "", progress: Callable[[int, int, str], None] | None = None):
        self.tally, self.company = tally, company
        self.start, self.end, self.tz, self.currency = period_start, period_end, tz, currency
        self.progress = progress or (lambda done, total, label: None)
        self.problems: list[str] = []
        self.rejected: list[str] = []
        self.rejected_total = 0
        self._seq = 0

    # ---- requests
    def _parse(self, xml: str, what: str) -> ET.Element:
        try:
            raw = self.tally.send(xml)
            return ET.fromstring(sanitize(raw))
        except ET.ParseError as e:
            raise TallyError(f"can't read Tally's {what}: {e}") from None

    def financial_year(self) -> tuple[int, int, str]:
        """(month, day, note): the financial year's first day, from the company's STARTINGFROM (PROBE: the field name)."""
        root = self._parse(_collection("CaAiJtCompany", "Company", "NAME, BOOKSFROM, STARTINGFROM"), "company details")
        for c in root.iter("COMPANY"):
            if _n(c.get("NAME") or c.findtext("NAME") or "") == _n(self.company):
                for tag in ("STARTINGFROM", "BOOKSFROM"):
                    d = _date(c.findtext(tag) or "")
                    if d:
                        return d.month, d.day, ("" if tag == "STARTINGFROM" else
                                                "the financial year start was taken from the books-beginning date")
        raise TallyError(f"the Tally company {self.company!r} isn't open in TallyPrime")

    def check_single_year(self) -> None:
        month, day, _ = self.financial_year()
        if fy_start_for(self.start, month, day) != fy_start_for(self.end, month, day):
            raise JournalFileError(
                "This period crosses a financial year end. Audit mode reads one financial year of a Tally company at a "
                "time: choose a period inside one year, or upload a general ledger and trial balance as files.", 409)

    # ---- accounts
    def _groups(self) -> dict[str, str]:
        root = self._parse(_collection("CaAiJtGroups", "Group", "NAME, PARENT", self.company), "groups")
        return {_n(g.get("NAME") or g.findtext("NAME") or ""): (g.findtext("PARENT") or "").strip()
                for g in root.iter("GROUP") if (g.get("NAME") or g.findtext("NAME"))}

    def _primary(self, group: str, parents: dict[str, str]) -> str:
        seen, g = set(), group
        while g and _n(g) not in seen:
            seen.add(_n(g))
            if _n(g) in PRIMARY_CLASS:
                return _n(g)
            g = parents.get(_n(g), "")
        return ""

    def _voucher_types(self) -> dict[str, str]:
        root = self._parse(_collection("CaAiJtVchTypes", "VoucherType", "NAME, PARENT", self.company), "voucher types")
        return {_n(v.get("NAME") or v.findtext("NAME") or ""): (v.findtext("PARENT") or "").strip()
                for v in root.iter("VOUCHERTYPE") if (v.get("NAME") or v.findtext("NAME"))}

    def _base_type(self, name: str, parents: dict[str, str]) -> str | None:
        """journal/sales/... for an accounting voucher type; None for a type that has no accounting effect."""
        seen, t = set(), name
        while t and _n(t) not in seen:
            seen.add(_n(t))
            if _n(t) in NON_ACCOUNTING:
                return None
            if _n(t) in RESERVED_BASE:
                return RESERVED_BASE[_n(t)]
            t = parents.get(_n(t), "")
        return "other"

    def _ledger_masters(self) -> list[tuple[str, str]]:
        """(name, group) for every ledger. No period variables are sent and no balance is asked for."""
        root = self._parse(_collection("CaAiJtLedgers", "Ledger", "NAME, PARENT", self.company), "ledgers")
        out = []
        for led in root.iter("LEDGER"):
            name = " ".join((led.get("NAME") or led.findtext("NAME") or "").split())
            if name:
                out.append((name, " ".join((led.findtext("PARENT") or "").split())))
        return out

    def _trial_balance(self, ledgers: set[str], groups: set[str]) -> dict[str, tuple[Decimal, Decimal]]:
        """{ledger: (opening, closing)} debit-positive, from the Trial Balance report for the period.

        The real report can come back group-wise (probe of CA AI LAB, 2026-12-18: nested groups that double-count inside
        their parents, closing columns only). Only a ledger-wise answer is accepted: it must have opening columns, its rows
        must be ledgers (group rows are skipped), no row may carry both a Dr and a Cr figure, and opening and closing must
        each add up to zero. Anything else is refused rather than mis-tied."""
        root = self._parse(trial_balance_request(self.company, self.start, self.end), "trial balance")
        refuse = TallyError("TallyPrime's Trial Balance report didn't come back ledger by ledger with opening and closing "
                            "balances, so Entryloc can't use it: upload a trial balance file instead")
        rows: list[tuple[str, ET.Element]] = []
        pending: str | None = None
        for el in root:
            if el.tag == "DSPACCNAME":
                pending = " ".join((el.findtext("DSPDISPNAME") or "").split())
            elif el.tag == "DSPACCINFO" and pending is not None:
                rows.append((pending, el))
                pending = None
        if not rows or not any(info.find("DSPOPDRAMT") is not None or info.find("DSPOPCRAMT") is not None for _, info in rows):
            raise refuse

        def amt(info: ET.Element, tag: str) -> Decimal:
            el = info.find(tag)
            raw = ((el.findtext(tag + "A") if el is not None else None) or (el.text if el is not None else "") or "").strip()
            try:
                return parse_amount_checked(raw)[0] if raw else ZERO
            except ValueError:
                raise refuse from None
        led = {_n(x) for x in ledgers}
        grp = {_n(x) for x in groups}
        out: dict[str, tuple[Decimal, Decimal]] = {}
        for name, info in rows:
            if _n(name) in grp and _n(name) not in led:
                continue  # a group's subtotal, not a ledger
            od, oc = amt(info, "DSPOPDRAMT"), amt(info, "DSPOPCRAMT")
            cd, cc = amt(info, "DSPCLDRAMT"), amt(info, "DSPCLCRAMT")
            if (od and oc) or (cd and cc):
                raise refuse  # one row with both a Dr and a Cr figure is a period total, not a balance
            # Tally writes Dr as a negative and Cr as a positive amount: debit-positive = -(Dr + Cr)
            out[name] = (-(od + oc), -(cd + cc))
        if not out or not (set(map(_n, out)) & led):
            raise refuse
        if sum((o for o, _ in out.values()), ZERO) != ZERO or sum((c for _, c in out.values()), ZERO) != ZERO:
            raise refuse
        return out

    def _problem(self, text: str) -> None:
        if len(self.problems) < 300:
            self.problems.append(text)

    def _reject(self, text: str) -> None:
        self.rejected_total += 1
        if len(self.rejected) < MAX_LISTED_REJECTED:
            self.rejected.append(text)

    # ---- vouchers
    def _read_vouchers(self, vtypes: dict[str, str]) -> list[Journal]:
        chunks = month_chunks(self.start, self.end)
        journals: dict[str, Journal] = {}
        skipped: dict[str, int] = {}
        for i, (frm, to) in enumerate(chunks, 1):
            self.progress(i - 1, len(chunks), f"Reading {frm:%B %Y} from TallyPrime: {i - 1} of {len(chunks)} months")
            root = self._parse(daybook_request(self.company, frm, to), f"Day Book for {frm:%B %Y}")
            for v in root.iter("VOUCHER"):
                j = self._voucher(v, frm, to, vtypes, skipped)
                if j is None:
                    continue
                if j.key in journals:
                    self._problem(f"voucher {j.number} ({j.key}) was returned twice; the second copy was dropped")
                    continue
                journals[j.key] = j
        self.progress(len(chunks), len(chunks), f"Read {len(chunks)} months from TallyPrime")
        for name, n in sorted(skipped.items()):
            self._problem(f"{n} {name} voucher(s) have no accounting effect and were left out")
        return sort_journals(list(journals.values()))

    def _voucher(self, v: ET.Element, frm: date, to: date, vtypes: dict[str, str], skipped: dict[str, int]) -> Journal | None:
        vtype = _t(v, "VOUCHERTYPENAME") or " ".join((v.get("VCHTYPE") or "").split())
        number = _t(v, "VOUCHERNUMBER")
        label = f"{vtype} {number}".strip() or "(unnamed voucher)"
        posting = _date(v.findtext("DATE") or "")
        if posting is None:
            self._reject(f"{label}: no readable date")
            return None
        if not (frm <= posting <= to):
            self._problem(f"voucher {label} dated {posting} was returned for {frm}..{to}; dropped")
            return None
        base = self._base_type(vtype, vtypes)
        if base is None:
            skipped[vtype or "unnamed"] = skipped.get(vtype or "unnamed", 0) + 1
            return None
        master, guid = _t(v, "MASTERID"), _t(v, "GUID")
        self._seq += 1
        key = f"masterid:{master}" if master else (f"guid:{guid}" if guid else f"{vtype}|{number}|{posting:%Y%m%d}|{self._seq}")
        entries = v.findall("ALLLEDGERENTRIES.LIST") or v.findall("LEDGERENTRIES.LIST")
        allocs = [a for inv in v.findall("ALLINVENTORYENTRIES.LIST") + v.findall("INVENTORYENTRIES.LIST")
                  for a in inv.findall("ACCOUNTINGALLOCATIONS.LIST")]
        try:
            with_alloc = [self._line(e, label) for e in entries + allocs]
            without = [self._line(e, label) for e in entries]
        except ValueError as e:
            self._reject(f"{label}: {e}")
            return None
        use = with_alloc
        if allocs and not _balanced(with_alloc) and _balanced(without):
            use = without
            self._problem(f"inventory allocations looked duplicated on {label}; they were left out")
        flags = set()
        if _yes(v, "ISCANCELLED"):
            flags.add("cancelled")
        if _yes(v, "ISOPTIONAL"):
            flags.add("optional")
        if _yes(v, "ISPOSTDATED"):
            flags.add("post_dated")
        if not use and "cancelled" not in flags:
            self._problem(f"voucher {label} has no ledger lines and was left out")
            return None
        lines = [Line(n, name, d, c, "") for n, (name, d, c) in enumerate(use, 1)]
        return Journal(
            key=key, number=number, jtype=vtype, base_type=base, manual=(base == "journal"), posting_date=posting,
            entry_date=None, document_date=_date(_t(v, "REFERENCEDATE")), document_ref=_t(v, "REFERENCE"),
            entered_by=_t(v, "ENTEREDBY") if v.find("ENTEREDBY") is not None else None,
            modified_by=_t(v, "ALTEREDBY") if v.find("ALTEREDBY") is not None else None, modified_at=None,
            narration=" ".join((v.findtext("NARRATION") or "").split()), flags=frozenset(flags), lines=lines,
            source_ref=f"masterid {master}" if master else label)

    def _line(self, e: ET.Element, label: str) -> tuple[str, Decimal, Decimal]:
        name = _t(e, "LEDGERNAME")
        if not name:
            raise ValueError("a ledger line has no ledger name")
        raw = (e.findtext("AMOUNT") or "").strip()
        try:
            amount = parse_amount_checked(raw)[0] if raw else ZERO
        except ValueError:
            raise ValueError(f"ledger {name}: the amount {raw!r} isn't a number") from None
        deemed = (e.findtext("ISDEEMEDPOSITIVE") or "").strip().casefold()
        if amount != 0 and deemed in ("yes", "no") and (deemed == "yes") != (amount < 0):
            self._problem(f"{label}: ISDEEMEDPOSITIVE disagrees with the sign of the amount on {name}; the amount's sign was used")
        return (name, -amount, ZERO) if amount < 0 else (name, ZERO, amount)

    # ---- everything
    def read(self, tb_file: tuple[bytes, str] | None = None) -> Dataset:
        month, day, fy_note = self.financial_year()
        if fy_start_for(self.start, month, day) != fy_start_for(self.end, month, day):
            raise JournalFileError("This period crosses a financial year end; choose a period inside one year.", 409)
        if fy_note:
            self._problem(fy_note)
        parents = self._groups()
        vtypes = self._voucher_types()
        journals = self._read_vouchers(vtypes)
        masters = self._ledger_masters()
        accounts: dict[str, Account] = {}
        retained = None
        for name, group in masters:
            primary = self._primary(group, parents)
            cls = PRIMARY_CLASS.get(primary, "other")
            if _n(name) == RETAINED:
                cls, retained = "equity", name
            accounts[name] = Account(name, name, "", group, cls, "source")
        for j in journals:
            for ln in j.lines:
                if ln.account not in accounts:
                    accounts[ln.account] = Account(ln.account, ln.account, "", "", "other", "guessed")
                    self._problem(f"ledger {ln.account} is used in vouchers but isn't in Tally's ledger list; its class is unknown")
        tb: list[TBRow] | None
        if tb_file is not None:
            tb = self._tb_from_file(tb_file, accounts)
        else:
            rows = self._trial_balance({n for n, _ in masters}, set(parents))
            for name in rows:
                if name not in accounts:
                    accounts[name] = Account(name, name, "", "", "other", "guessed")
            tb = [TBRow(name, o, c) for name, (o, c) in rows.items()]
        total = len(journals)
        caps = {
            "entry_date": "no",
            "users": presence_capability(sum(1 for j in journals if j.entered_by), total, any(j.entered_by is not None for j in journals)),
            "document_date": presence_capability(sum(1 for j in journals if j.document_date), total, True),
            "manual_flag": "yes", "voucher_flags": "yes", "account_classes": "yes",
        }
        if caps["users"] == "no":
            self._problem("TallyPrime recorded no user names on these vouchers (they appear only with Security Control or users set up)")
        return Dataset(
            source="tally", source_label=f"TallyPrime company '{self.company}'", period_start=self.start, period_end=self.end,
            currency=self.currency, accounts=accounts, journals=journals, trial_balance=tb, capabilities=caps,
            load_problems=self.problems, rejected_rows=self.rejected, rejected_total=self.rejected_total, outside_period=0,
            timezone=self.tz)

    def _tb_from_file(self, tb_file: tuple[bytes, str], accounts: dict[str, Account]) -> list[TBRow]:
        from .ledger_file import read_tb_file
        rows, problems, has_opening = read_tb_file(tb_file[0], tb_file[1])
        self.problems.extend(problems)
        by_name = {norm_name(a.name): k for k, a in accounts.items()}
        out = []
        for r in rows:
            key = by_name.get(norm_name(r.name or r.code))
            if key is None:
                key = r.name or r.code
                accounts[key] = Account(key, key, r.code, "", "other", "guessed")
            out.append(TBRow(key, r.opening if has_opening else None, r.closing))
        return out


def _balanced(lines: list[tuple[str, Decimal, Decimal]]) -> bool:
    return sum((d for _, d, _ in lines), ZERO) == sum((c for _, _, c in lines), ZERO)

