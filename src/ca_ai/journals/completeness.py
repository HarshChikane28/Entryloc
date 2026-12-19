"""Completeness: rebuild the trial balance from the journals and tie it to the client's trial balance, account by account.

Tests are only meaningful on a complete population. The check is exact (Decimal); the tolerance defaults to 0.00.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal

from .model import ZERO, Dataset, Journal, TBRow, population

MAX_TOLERANCE = Decimal("1.00")


@dataclass
class AccountTie:
    account: str
    opening: Decimal | None
    movement_dr: Decimal
    movement_cr: Decimal
    rebuilt: Decimal
    tb_closing: Decimal
    diff: Decimal                # client TB closing - rebuilt
    ties: bool
    in_tb: bool


@dataclass
class Completeness:
    status: str                  # complete | not_complete | not_checked
    reasons: list[str] = field(default_factory=list)
    accounts: list[AccountTie] = field(default_factory=list)
    accounts_total: int = 0
    accounts_differ: int = 0
    total_abs_diff: Decimal = ZERO
    journals_unbalanced: int = 0
    debit_total: Decimal = ZERO
    credit_total: Decimal = ZERO
    rejected_rows: int = 0
    outside_period: int = 0
    excluded_flagged: int = 0
    accounts_not_in_tb: int = 0
    tb_opening_total: Decimal | None = None
    tb_closing_total: Decimal | None = None
    tolerance: Decimal = ZERO

    def summary(self) -> dict:
        return {"status": self.status, "reasons": list(self.reasons), "accounts_total": self.accounts_total,
                "accounts_differ": self.accounts_differ, "total_abs_diff": f"{self.total_abs_diff:.2f}",
                "journals_unbalanced": self.journals_unbalanced, "debit_total": f"{self.debit_total:.2f}",
                "credit_total": f"{self.credit_total:.2f}", "rejected_rows": self.rejected_rows,
                "outside_period": self.outside_period, "excluded_flagged": self.excluded_flagged,
                "accounts_not_in_tb": self.accounts_not_in_tb, "tolerance": f"{self.tolerance:.2f}",
                "tb_opening_total": None if self.tb_opening_total is None else f"{self.tb_opening_total:.2f}",
                "tb_closing_total": None if self.tb_closing_total is None else f"{self.tb_closing_total:.2f}"}


def _d(x: Decimal) -> str:
    return f"{x:,.2f}"


def check_completeness(ds: Dataset, tolerance: Decimal = ZERO) -> Completeness:
    if not (ZERO <= tolerance <= MAX_TOLERANCE):
        raise ValueError("the tolerance must be between 0.00 and 1.00")
    pop = population(ds.journals)
    out = Completeness(status="complete", rejected_rows=ds.rejected_total, outside_period=ds.outside_period,
                       excluded_flagged=len(ds.journals) - len(pop), tolerance=tolerance)
    unbalanced = [j for j in pop if not j.balanced]
    out.journals_unbalanced = len(unbalanced)
    out.debit_total = sum((j.value for j in pop), ZERO)
    out.credit_total = sum((j.credits for j in pop), ZERO)
    move_dr: dict[str, Decimal] = {}
    move_cr: dict[str, Decimal] = {}
    for j in pop:
        for ln in j.lines:
            move_dr[ln.account] = move_dr.get(ln.account, ZERO) + ln.debit
            move_cr[ln.account] = move_cr.get(ln.account, ZERO) + ln.credit
    failures: list[str] = []
    tb_reason = ""
    if ds.trial_balance is None:
        tb_reason = "no trial balance was supplied, so the journals can't be tied to the client's figures"
    elif ds.trial_balance and all(t.opening is None for t in ds.trial_balance):
        tb_reason = "the trial balance has no opening balances"
    if tb_reason:
        _add_integrity(out, ds, unbalanced, failures)
        out.status = "not_complete" if failures else "not_checked"
        out.reasons = failures + [tb_reason]
        out.accounts_total = len(set(move_dr) | set(move_cr))
        return out
    tb: dict[str, TBRow] = {t.account: t for t in ds.trial_balance or []}
    keys = sorted(set(tb) | set(move_dr) | set(move_cr))
    rows: list[AccountTie] = []
    for k in keys:
        row = tb.get(k)
        dr, cr = move_dr.get(k, ZERO), move_cr.get(k, ZERO)
        opening = (row.opening if row else None)
        closing = row.closing if row else ZERO
        rebuilt = (opening or ZERO) + dr - cr
        diff = closing - rebuilt
        rows.append(AccountTie(k, opening, dr, cr, rebuilt, closing, diff, abs(diff) <= tolerance, row is not None))
    out.accounts = rows
    out.accounts_total = len(rows)
    out.accounts_differ = sum(1 for r in rows if not r.ties)
    out.total_abs_diff = sum((abs(r.diff) for r in rows if not r.ties), ZERO)
    out.accounts_not_in_tb = sum(1 for r in rows if not r.in_tb)
    out.tb_opening_total = sum(((t.opening or ZERO) for t in ds.trial_balance), ZERO)
    out.tb_closing_total = sum((t.closing for t in ds.trial_balance), ZERO)
    _add_integrity(out, ds, unbalanced, failures)
    if out.accounts_differ:
        names = ", ".join(f"{ds.accounts[r.account].name if r.account in ds.accounts else r.account} "
                          f"({'+' if r.diff > 0 else '-'}{_d(abs(r.diff))})" for r in rows if not r.ties)
        failures.append(f"{out.accounts_differ} account(s) don't tie to the client's trial balance: {names[:300]}")
    if out.accounts_not_in_tb:
        failures.append(f"{out.accounts_not_in_tb} account(s) used in journals are not in the client's trial balance")
    if abs(out.tb_opening_total) > tolerance:
        failures.append(f"the client's trial balance doesn't balance at the start (opening total {_d(out.tb_opening_total)})")
    if abs(out.tb_closing_total) > tolerance:
        failures.append(f"the client's trial balance doesn't balance at the end (closing total {_d(out.tb_closing_total)})")
    out.reasons = failures
    out.status = "complete" if not failures else "not_complete"
    return out


def _add_integrity(out: Completeness, ds: Dataset, unbalanced: list[Journal], failures: list[str]) -> None:
    if unbalanced:
        diff = out.debit_total - out.credit_total
        word = "exceed" if diff > 0 else "fall short of"
        failures.append(f"{len(unbalanced)} journal(s) don't balance; in total debits {word} credits by {_d(abs(diff))}")
    if ds.rejected_total:
        failures.append(f"{ds.rejected_total} row(s) couldn't be read")


def roll_forward(rows: list[TBRow], accounts: dict, retained_key: str | None, period_starts_fy: bool
                 ) -> tuple[list[TBRow], list[str]]:
    """Tally and QuickBooks give the balance at the day before the period starts. When the period starts on the financial
    year's first day, last year's profit or loss belongs in retained earnings, not in the income and expense accounts:
    their opening becomes 0 and retained earnings absorbs their balances. Otherwise nothing changes."""
    if not period_starts_fy:
        return rows, []
    pl = [r for r in rows if r.account in accounts and accounts[r.account].cls in ("revenue", "expense")]
    carried = sum(((r.opening or ZERO) for r in pl), ZERO)
    if retained_key is None or not any(r.account == retained_key for r in rows):
        if carried != ZERO:
            return rows, ["no retained-earnings account was found, so last year's profit or loss was not moved out of "
                          "the income and expense accounts' opening balances"]
        return rows, []
    out = []
    for r in rows:
        if r in pl:
            out.append(TBRow(r.account, ZERO, r.closing))
        elif r.account == retained_key:
            out.append(TBRow(r.account, (r.opening or ZERO) + carried, r.closing))
        else:
            out.append(r)
    return out, []
