"""New ledgers: what a batch needs that isn't in the client's ledger list yet (Harsh, 2026-11-16: "the creation of
ledgers is not yet introduced as the feature which is the biggest hold back in the product").

A new ledger is proposed by the CA (while reviewing a line) or by the model (when a statement line names a party or
expense that isn't in the list). The CA approves, edits or rejects every proposal. Code creates approved ledgers in
the shadow company, then in the live company, before the vouchers that use them. The checks here run before any of
that, so nothing made up reaches Tally:

- the group must be one of Tally's groups (the 28 predefined ones, or a group the client's ledger list already uses);
- a model-proposed name must appear in the statement line it came from (no invented parties);
- a name must not clash with an existing ledger or another open proposal (Tally refuses duplicates);
- a GSTIN must pass the format and check-character test.
"""
from __future__ import annotations

import re
from typing import Iterable

from .gst import check_gstin
from .sheet_import import LedgerRec, ledger_xml

# TallyPrime's 28 predefined groups (15 primary, 13 sub-groups), as in a new company's Chart of Accounts.
TALLY_GROUPS = (
    "Bank Accounts", "Bank OD A/c", "Branch / Divisions", "Capital Account", "Cash-in-Hand", "Current Assets",
    "Current Liabilities", "Deposits (Asset)", "Direct Expenses", "Direct Incomes", "Duties & Taxes", "Fixed Assets",
    "Indirect Expenses", "Indirect Incomes", "Investments", "Loans & Advances (Asset)", "Loans (Liability)",
    "Misc. Expenses (ASSET)", "Provisions", "Purchase Accounts", "Reserves & Surplus", "Sales Accounts",
    "Secured Loans", "Stock-in-Hand", "Sundry Creditors", "Sundry Debtors", "Suspense A/c", "Unsecured Loans",
)

# Details a new ledger may carry, and the Tally field each one becomes (see sheet_import.ledger_xml).
DETAIL_FIELDS = {
    "gstin": "GSTIN", "gst_registration_type": "GST registration type", "pan": "PAN", "address": "address lines",
    "state": "state", "country": "country", "pincode": "pincode", "bank_holder": "account holder",
    "bank_account": "account number", "bank_ifsc": "IFSC", "bank_name": "bank", "bank_branch": "branch",
}


class NewLedgerError(ValueError):
    """A proposed ledger that can't be accepted as it stands."""


def clean_name(name: object) -> str:
    return " ".join(str(name or "").split())


def key(name: object) -> str:
    return clean_name(name).casefold()


def allowed_groups(existing_groups: Iterable[str] = ()) -> dict[str, str]:
    """casefolded group -> its spelling, for Tally's predefined groups plus the groups the client already uses."""
    out = {g.casefold(): g for g in TALLY_GROUPS}
    for g in existing_groups:
        g = clean_name(g)
        if g and g.casefold() not in out:
            out[g.casefold()] = g
    return out


def check_group(group: object, existing_groups: Iterable[str] = ()) -> str:
    groups = allowed_groups(existing_groups)
    found = groups.get(key(group))
    if not found:
        raise NewLedgerError(f"Tally has no group {clean_name(group)!r}; use one of: {', '.join(sorted(groups.values()))}")
    return found


def clean_details(details: dict | None) -> dict:
    """Keep the known fields, trimmed; 'address' becomes a list of lines. A GSTIN must be valid."""
    out: dict = {}
    for field, value in (details or {}).items():
        if field not in DETAIL_FIELDS:
            raise NewLedgerError(f"unknown ledger detail {field!r}; known: {', '.join(DETAIL_FIELDS)}")
        if field == "address":
            lines = value if isinstance(value, list) else str(value or "").split("\n")
            lines = [clean_name(x) for x in lines if clean_name(x)]
            if lines:
                out["address"] = lines
            continue
        value = clean_name(value)
        if value:
            out[field] = value
    if "gstin" in out:
        check = check_gstin(out["gstin"])
        if not check.valid:
            raise NewLedgerError(f"GSTIN {out['gstin']}: {'; '.join(check.problems)}")
        out["gstin"] = check.gstin
    return out


def name_in_text(name: str, text: str) -> bool:
    """True if the name appears in the text as whole words, ignoring case and punctuation (e.g. 'Rajesh Traders' in
    'NEFT-RAJESH TRADERS-INV 22'). Guards against the model inventing a party the statement doesn't name."""
    words = lambda s: re.sub(r"[^0-9a-z]+", " ", s.casefold()).split()  # noqa: E731
    want, have = words(name), words(text)
    if not want:
        return False
    n = len(want)
    return any(have[i:i + n] == want for i in range(len(have) - n + 1))


def to_tally_xml(name: str, group: str, details: dict, books_from: str) -> str:
    """The LEDGER element to import, in the formats proven on a real TallyPrime in test v2 (2026-11-07)."""
    led = LedgerRec(name=name, group=group, addresses=list(details.get("address", [])))
    led.fields = {k: v for k, v in details.items() if k != "address"}
    return ledger_xml(led, books_from, with_bills=False)
