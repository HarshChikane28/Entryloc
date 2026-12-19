"""Read the journals, accounts and trial balance of a QuickBooks Online company, read-only (GET requests only).

Journal lines come from the JournalReport, who entered each transaction and when from the TransactionList (with the
transactions' own MetaData as a fallback). Report column keys and the TransactionList audit columns are marked PROBE:
scripts/probe_qbo_audit.py captures their real shape on a sandbox company. Requests are chunked by calendar month.
"""
from __future__ import annotations

from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Callable
from zoneinfo import ZoneInfo

from ...money import parse_amount_checked
from ...quickbooks import QuickBooksError
from ..completeness import roll_forward
from ..model import (MAX_LISTED_REJECTED, ZERO, Account, Dataset, Journal, JournalFileError, Line, TBRow, fy_start_for,
                     presence_capability, sort_journals)
from .guards import ReadOnlyQuickBooks
from .tally_reader import month_chunks

CLASS_BY_TYPE = {
    "Bank": "cash", "Accounts Receivable": "receivable", "Accounts Payable": "payable", "Income": "revenue",
    "Other Income": "revenue", "Cost of Goods Sold": "expense", "Expense": "expense", "Other Expense": "expense",
    "Equity": "equity", "Credit Card": "liability", "Other Current Liability": "liability",
    "Long Term Liability": "liability", "Other Current Asset": "asset", "Fixed Asset": "asset", "Other Asset": "asset",
}
SUSPENSE_WORDS = ("suspense", "clearing", "ask my accountant")
BASE_BY_TXN = {"journal entry": "journal", "invoice": "sales", "sales receipt": "sales", "bill": "purchase",
               "payment": "receipt", "deposit": "receipt", "expense": "payment", "check": "payment", "refund": "payment",
               "transfer": "contra", "credit memo": "credit_note", "vendor credit": "debit_note"}
ENTITY_BY_TXN = {"journal entry": "JournalEntry", "invoice": "Invoice", "sales receipt": "SalesReceipt", "bill": "Bill",
                 "payment": "Payment", "deposit": "Deposit", "expense": "Purchase", "check": "Purchase",
                 "refund": "RefundReceipt", "transfer": "Transfer", "credit memo": "CreditMemo",
                 "vendor credit": "VendorCredit", "bill payment (check)": "BillPayment",
                 "bill payment (credit card)": "BillPayment", "bill payment": "BillPayment",
                 "credit card expense": "Purchase", "cash expense": "Purchase"}
FALLBACK_ENTITIES = ("Invoice", "Bill", "JournalEntry", "Payment", "BillPayment", "Purchase", "Deposit", "Transfer",
                     "SalesReceipt", "CreditMemo", "VendorCredit", "RefundReceipt")
TITLE_KEYS = {"date": "tx_date", "transaction type": "txn_type", "num": "doc_num", "name": "name",
              "memo/description": "memo", "memo": "memo", "account": "account_name", "debit": "debt_amt",
              "credit": "credt_amt", "created by": "create_by", "date created": "create_date",
              "last modified by": "last_mod_by", "last modified": "last_mod_date"}
MONTHS = {m: i for i, m in enumerate(["january", "february", "march", "april", "may", "june", "july", "august",
                                      "september", "october", "november", "december"], 1)}


def base_type_for(txn_type: str) -> str:
    t = " ".join((txn_type or "").split()).casefold()
    if t.startswith("bill payment"):
        return "payment"
    return BASE_BY_TXN.get(t, "other")


def column_keys(report: dict) -> list[str]:
    keys = []
    for col in (report.get("Columns") or {}).get("Column", []):
        key = next((m.get("Value") for m in col.get("MetaData", []) if m.get("Name") == "ColKey"), None)
        title = TITLE_KEYS.get((col.get("ColTitle") or "").strip().casefold())
        keys.append(key or title or ("account_name" if col.get("ColType") == "Account" else (col.get("ColType") or "")))
    return keys


def flatten_report(report: dict) -> list[dict]:
    """Every Data row of a report (sections walked recursively) as {column key: value, column key + '_id': id}.
    Date, type and number are filled forward inside a transaction until a row names a new transaction type."""
    keys = column_keys(report)
    out: list[dict] = []

    def row_values(col_data: list[dict]) -> dict:
        d: dict = {}
        for i, cell in enumerate(col_data):
            if i < len(keys) and keys[i]:
                text = (cell.get("value") or "").strip()
                if keys[i] == "tx_date" and text.startswith("0-00"):
                    text = ""  # QuickBooks writes "0-00-00" on the continuation rows of a transaction
                d[keys[i]] = text
                if cell.get("id"):
                    d[keys[i] + "_id"] = str(cell["id"])
        return d

    def walk(rows: dict | None, ctx: dict) -> None:
        for row in (rows or {}).get("Row", []):
            kind = row.get("type") or ("Section" if "Rows" in row else "Data")
            local = dict(ctx)
            if kind == "Section":
                head = row_values((row.get("Header") or {}).get("ColData", []))
                if head.get("txn_type") or head.get("tx_date"):
                    local = {k: head.get(k, "") for k in ("tx_date", "txn_type", "txn_type_id", "doc_num")}
                walk(row.get("Rows"), local)
            elif kind == "Data":
                vals = row_values(row.get("ColData", []))
                if vals.get("txn_type"):
                    local = {k: vals.get(k, "") for k in ("tx_date", "txn_type", "txn_type_id", "doc_num")}
                else:
                    for k in ("tx_date", "txn_type", "txn_type_id", "doc_num"):
                        if not vals.get(k):
                            vals[k] = local.get(k, "")
                ctx.update(local)  # later rows of the same parent continue the same transaction
                out.append(vals)

    walk(report.get("Rows"), {})
    return out


def _dec(text: str) -> Decimal:
    return parse_amount_checked(text)[0] if (text or "").strip() else ZERO


def _to_date(text: str, tz: ZoneInfo) -> date | None:
    text = (text or "").strip()
    if not text:
        return None
    try:
        dt = datetime.fromisoformat(text.replace("Z", "+00:00") if text.endswith("Z") else text)
    except ValueError:
        return None
    return (dt.astimezone(tz) if dt.tzinfo else dt).date()


def _to_dt(text: str, tz: ZoneInfo) -> datetime | None:
    text = (text or "").strip()
    try:
        dt = datetime.fromisoformat(text.replace("Z", "+00:00") if text.endswith("Z") else text)
    except ValueError:
        return None
    return dt.astimezone(tz) if dt.tzinfo else dt


class QboJournalReader:
    def __init__(self, qb: ReadOnlyQuickBooks, period_start: date, period_end: date, tz: str, currency: str = "",
                 progress: Callable[[int, int, str], None] | None = None):
        self.qb, self.start, self.end, self.tz_name = qb, period_start, period_end, tz
        self.tz = ZoneInfo(tz)
        self.currency = currency
        self.progress = progress or (lambda done, total, label: None)
        self.problems: list[str] = []
        self.rejected: list[str] = []
        self.rejected_total = 0
        self.fy_month = 1

    def _problem(self, text: str) -> None:
        if len(self.problems) < 300:
            self.problems.append(text)

    def _reject(self, text: str) -> None:
        self.rejected_total += 1
        if len(self.rejected) < MAX_LISTED_REJECTED:
            self.rejected.append(text)

    def company(self) -> dict:
        info = self.qb.company_info()
        month = info.get("FiscalYearStartMonth")
        self.fy_month = MONTHS.get(str(month).strip().casefold(), 1) if month else 1
        return info

    def check_single_year(self) -> None:
        self.company()
        if fy_start_for(self.start, self.fy_month) != fy_start_for(self.end, self.fy_month):
            raise JournalFileError(
                "This period crosses a financial year end. Audit mode reads one financial year of a QuickBooks company at "
                "a time: choose a period inside one year, or upload a general ledger and trial balance as files.", 409)

    # ---- the pieces
    def _accounts(self) -> tuple[dict[str, Account], dict[str, str], str | None]:
        accounts: dict[str, Account] = {}
        by_name: dict[str, str] = {}
        retained = None
        for a in self.qb.accounts():
            cls = CLASS_BY_TYPE.get(a["type"] or "", "other")
            if any(w in (a["full_name"] or "").casefold() for w in SUSPENSE_WORDS):
                cls = "suspense"
            accounts[a["id"]] = Account(a["id"], a["full_name"], "", f"{a['type'] or ''} {a['sub_type'] or ''}".strip(), cls, "source")
            by_name[(a["full_name"] or "").casefold()] = a["id"]
            by_name.setdefault((a["name"] or "").casefold(), a["id"])
            if a.get("sub_type") == "RetainedEarnings":
                retained = a["id"]
        return accounts, by_name, retained

    def _account_key(self, vals: dict, accounts: dict[str, Account], by_name: dict[str, str]) -> str | None:
        aid = vals.get("account_name_id")
        name = vals.get("account_name", "")
        if aid and aid in accounts:
            return aid
        if name and name.casefold() in by_name:
            return by_name[name.casefold()]
        if aid:  # an inactive account the account list doesn't show
            accounts[aid] = Account(aid, name or aid, "", "", "other", "guessed")
            self._problem(f"account {name or aid} isn't in QuickBooks' active account list; its class is unknown")
            return aid
        return None

    def _journal_lines(self, accounts: dict[str, Account], by_name: dict[str, str]) -> dict[str, dict]:
        chunks = month_chunks(self.start, self.end)
        txns: dict[str, dict] = {}
        for i, (frm, to) in enumerate(chunks, 1):
            self.progress(i - 1, len(chunks), f"Reading {frm:%B %Y} from QuickBooks: {i - 1} of {len(chunks)} months")
            report = self.qb.report("JournalReport", {"start_date": frm.isoformat(), "end_date": to.isoformat(),
                                                      "accounting_method": "Accrual"})
            for vals in flatten_report(report):
                txn = (vals.get("txn_type") or "").strip()
                posting = _to_date(vals.get("tx_date", ""), self.tz)
                if not txn or posting is None:
                    self._reject(f"JournalReport row with no transaction type or date: {vals.get('memo', '')[:60]!r}")
                    continue
                tid = vals.get("txn_type_id")
                if not tid:
                    tid = f"{vals.get('doc_num', '')}@{posting.isoformat()}"
                    self._problem(f"{txn} {vals.get('doc_num', '')} has no QuickBooks id in the report; it was keyed by number and date")
                key = f"{txn}:{tid}"
                try:
                    debit = _dec(vals.get("debt_home_amt") or vals.get("debt_amt", ""))
                    credit = _dec(vals.get("credit_home_amt") or vals.get("credt_amt", ""))
                except ValueError:
                    self._reject(f"{key}: an amount isn't a number")
                    continue
                akey = self._account_key(vals, accounts, by_name)
                if akey is None and debit == 0 and credit == 0:
                    continue  # QuickBooks closes each transaction with an empty spacer row
                if akey is None:
                    self._reject(f"{key}: a line has no account")
                    continue
                t = txns.setdefault(key, {"txn": txn, "id": tid, "num": vals.get("doc_num", ""), "date": posting,
                                          "memo": vals.get("memo", ""), "lines": []})
                t["lines"].append(Line(len(t["lines"]) + 1, akey, debit, credit, vals.get("memo", "")))
        self.progress(len(chunks), len(chunks), f"Read {len(chunks)} months from QuickBooks")
        return txns

    def _audit_fields(self, txns: dict[str, dict]) -> tuple[dict[str, dict], bool]:
        """(key → {by, created, mod_by, mod_at}, whether user names are known). Falls back to each transaction's MetaData."""
        found: dict[str, dict] = {}
        users = False
        try:
            for frm, to in month_chunks(self.start, self.end):
                report = self.qb.report("TransactionList", {
                    "start_date": frm.isoformat(), "end_date": to.isoformat(),
                    "columns": "tx_date,txn_type,doc_num,create_by,create_date,last_mod_by,last_mod_date"})
                keys = column_keys(report)
                if "create_date" not in keys:
                    raise KeyError("create_date")
                for vals in flatten_report(report):
                    tid, txn = vals.get("txn_type_id"), vals.get("txn_type")
                    if tid and txn:
                        found[f"{txn}:{tid}"] = {"by": vals.get("create_by", ""), "created": vals.get("create_date", ""),
                                                 "mod_by": vals.get("last_mod_by", ""), "mod_at": vals.get("last_mod_date", "")}
                        users = users or "create_by" in keys
            return found, users
        except (KeyError, QuickBooksError):
            self._problem("QuickBooks' transaction list didn't give who entered each transaction; entry dates come from each "
                          "transaction's own record and user names are not available")
        found = {}
        by_entity: dict[str, dict] = {}
        for entity in FALLBACK_ENTITIES:
            for rec in self.qb.query(entity, f"TxnDate >= '{self.start.isoformat()}' AND TxnDate <= '{self.end.isoformat()}'"):
                by_entity[f"{entity}:{rec.get('Id')}"] = rec.get("MetaData") or {}
        for key, t in txns.items():
            entity = ENTITY_BY_TXN.get(t["txn"].casefold())
            meta = by_entity.get(f"{entity}:{t['id']}") if entity else None
            if meta:
                found[key] = {"by": "", "created": meta.get("CreateTime", ""), "mod_by": "", "mod_at": meta.get("LastUpdatedTime", "")}
        return found, False

    def _trial_balance(self, accounts: dict[str, Account], by_name: dict[str, str], as_of: date) -> dict[str, Decimal]:
        fy = fy_start_for(as_of, self.fy_month)
        report = self.qb.report("TrialBalance", {"start_date": fy.isoformat(), "end_date": as_of.isoformat(),
                                                 "accounting_method": "Accrual"})
        out: dict[str, Decimal] = {}
        for vals in flatten_report(report):
            name = vals.get("account_name") or vals.get("account") or ""
            if not name or name.strip().casefold() in ("total", "totals"):
                continue
            key = self._account_key({"account_name": name, "account_name_id": vals.get("account_name_id", "")}, accounts, by_name)
            if key is None:
                self._problem(f"trial balance account {name!r} isn't in QuickBooks' account list; skipped")
                continue
            try:
                out[key] = out.get(key, ZERO) + _dec(vals.get("debit", "") or vals.get("debt_amt", "")) \
                    - _dec(vals.get("credit", "") or vals.get("credt_amt", ""))
            except ValueError:
                self._problem(f"trial balance figure for {name!r} isn't a number; taken as 0")
        return out

    # ---- everything
    def read(self) -> Dataset:
        self.company()
        if fy_start_for(self.start, self.fy_month) != fy_start_for(self.end, self.fy_month):
            raise JournalFileError("This period crosses a financial year end; choose a period inside one year.", 409)
        accounts, by_name, retained = self._accounts()
        txns = self._journal_lines(accounts, by_name)
        audit, users_known = self._audit_fields(txns)
        journals: list[Journal] = []
        for key, t in txns.items():
            a = audit.get(key, {})
            base = base_type_for(t["txn"])
            created = _to_dt(a.get("created", ""), self.tz)
            journals.append(Journal(
                key=key, number=t["num"], jtype=t["txn"], base_type=base, manual=(base == "journal" and t["txn"].casefold() == "journal entry"),
                posting_date=t["date"], entry_date=created.date() if created else None, document_date=None, document_ref="",
                entered_by=(a.get("by", "") if users_known else None), modified_by=(a.get("mod_by") or None) if users_known else None,
                modified_at=_to_dt(a.get("mod_at", ""), self.tz), narration=t["memo"], flags=frozenset(), lines=t["lines"],
                source_ref=key))
        journals = sort_journals(journals)
        end_tb = self._trial_balance(accounts, by_name, self.end)
        start_tb = self._trial_balance(accounts, by_name, self.start - timedelta(days=1))
        tb = [TBRow(k, start_tb.get(k, ZERO), end_tb.get(k, ZERO)) for k in sorted(set(end_tb) | set(start_tb))]
        tb, notes = roll_forward(tb, accounts, retained, self.start == fy_start_for(self.start, self.fy_month))
        self.problems.extend(notes)
        total = len(journals)
        caps = {
            "entry_date": presence_capability(sum(1 for j in journals if j.entry_date), total, True),
            "users": presence_capability(sum(1 for j in journals if j.entered_by), total, users_known),
            "document_date": "no", "voucher_flags": "no", "manual_flag": "yes", "account_classes": "yes",
        }
        return Dataset(
            source="quickbooks", source_label="QuickBooks Online company", period_start=self.start, period_end=self.end,
            currency=self.currency, accounts=accounts, journals=journals, trial_balance=tb, capabilities=caps,
            load_problems=self.problems, rejected_rows=self.rejected, rejected_total=self.rejected_total, outside_period=0,
            timezone=self.tz_name)
