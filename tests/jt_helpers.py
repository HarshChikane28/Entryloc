"""Builders for synthetic journal-testing data (every name here is made up)."""
from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal

from ca_ai.journals.model import Account, Dataset, Journal, Line, TBRow

D = Decimal
PS, PE = date(2025, 4, 1), date(2026, 3, 31)

ACCTS = {
    "1000": Account("1000", "Bank Current Account", "1000", "", "cash"),
    "1100": Account("1100", "Trade Debtors", "1100", "", "receivable"),
    "2100": Account("2100", "Trade Creditors", "2100", "", "payable"),
    "2900": Account("2900", "Suspense", "2900", "", "suspense"),
    "4000": Account("4000", "Sales", "4000", "", "revenue"),
    "5000": Account("5000", "Purchases", "5000", "", "expense"),
    "6100": Account("6100", "Rent", "6100", "", "expense"),
    "6300": Account("6300", "Office Costs", "6300", "", "expense"),
}


def jr(key, posting, lines, *, number=None, jtype="JNL", base="journal", manual=True, entry=None, doc=None, ref="",
       by="jsmith", narration="Monthly rent accrual", flags=(), mod_by=None):
    """lines: [(account, amount)] with debits positive and credits negative."""
    ls = [Line(i, a, D(str(x)) if D(str(x)) > 0 else D("0.00"), -D(str(x)) if D(str(x)) < 0 else D("0.00"), narration)
          for i, (a, x) in enumerate(lines, 1)]
    return Journal(key, key if number is None else number, jtype, base, manual, posting, entry, doc, ref, by, mod_by, None,
                   narration, frozenset(flags), ls)


CAPS = {"entry_date": "yes", "users": "yes", "document_date": "yes", "manual_flag": "yes", "voucher_flags": "yes",
        "account_classes": "yes"}


def ds(journals, *, tb=None, caps=None, accounts=None, start=PS, end=PE, **kw):
    return Dataset(source="file", source_label="test", period_start=start, period_end=end, currency="GBP",
                   accounts=dict(accounts or ACCTS), journals=list(journals), trial_balance=tb,
                   capabilities={**CAPS, **(caps or {})}, **kw)


def tb_for(journals, accounts=ACCTS, openings=None):
    """A trial balance that exactly matches the journals."""
    openings = openings or {}
    move = {k: D("0.00") for k in accounts}
    for j in journals:
        if {"cancelled", "optional"} & j.flags:
            continue
        for ln in j.lines:
            move[ln.account] = move.get(ln.account, D("0.00")) + ln.debit - ln.credit
    return [TBRow(k, D(str(openings.get(k, 0))), D(str(openings.get(k, 0))) + m) for k, m in move.items()]
