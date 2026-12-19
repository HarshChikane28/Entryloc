"""SHA-256 fingerprints: one of the books as loaded, one of the test results. Explanations are never part of either."""
from __future__ import annotations

import hashlib
from decimal import Decimal

from ..audit import _canonical
from .model import Dataset, Journal


def _d(x: Decimal | None) -> str | None:
    return None if x is None else f"{x:.2f}"


def _journal(j: Journal) -> dict:
    return {
        "key": j.key, "number": j.number, "jtype": j.jtype, "base_type": j.base_type, "manual": j.manual,
        "posting_date": j.posting_date.isoformat(),
        "entry_date": j.entry_date.isoformat() if j.entry_date else None,
        "document_date": j.document_date.isoformat() if j.document_date else None,
        "document_ref": j.document_ref, "entered_by": j.entered_by, "modified_by": j.modified_by,
        "modified_at": j.modified_at.isoformat() if j.modified_at else None,
        "narration": j.narration, "flags": sorted(j.flags),
        "lines": [[ln.line_no, ln.account, _d(ln.debit), _d(ln.credit), ln.description] for ln in j.lines],
    }


def input_fingerprint(ds: Dataset) -> str:
    """Depends on the period, accounts, journals (with lines) and trial balance only, never on parameters."""
    body = {
        "period": [ds.period_start.isoformat(), ds.period_end.isoformat()],
        "accounts": [[a.key, a.name, a.code, a.group] for a in sorted(ds.accounts.values(), key=lambda a: a.key)],
        "journals": [_journal(j) for j in sorted(ds.journals, key=lambda j: j.key)],
        "trial_balance": None if ds.trial_balance is None else
        [[t.account, _d(t.opening), _d(t.closing)] for t in sorted(ds.trial_balance, key=lambda t: t.account)],
    }
    return hashlib.sha256(_canonical(body).encode("utf-8")).hexdigest()


def results_fingerprint(rules_version: str, params: dict, classes: dict[str, str], completeness: dict,
                        tests: list[dict]) -> str:
    """tests: [{id, status, population_count, population_value, exceptions: [(journal key or subject, facts)]}]."""
    body = {
        "rules_version": rules_version, "params": params, "classes": dict(sorted(classes.items())),
        "completeness": completeness,
        "tests": [{"id": t["id"], "status": t["status"], "population_count": t["population_count"],
                   "population_value": t["population_value"],
                   "exceptions": sorted(([e[0] or "", e[1]] for e in t["exceptions"]),
                                        key=lambda x: _canonical(x))} for t in tests],
    }
    return hashlib.sha256(_canonical(body).encode("utf-8")).hexdigest()


def file_sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()
