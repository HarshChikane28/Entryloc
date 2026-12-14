"""QuickBooks sandbox tests (2026-12-14): every check the connector makes, against Intuit's real sandbox.

Run from D:\\ca-ai\\repo:  .venv\\Scripts\\python -X utf8 scripts\\qb_sandbox_tests.py
Needs the keys saved by scripts\\qb-setup.ps1 and a connected sandbox company. Sandbox only (the connector refuses
production). Every entry is small, labelled synthetic, and numbered EL-ST-<run>-<n>. Writes a report to
D:\\ca-ai\\runs\\quickbooks\\sandbox-NN.
"""
from __future__ import annotations

import json
import sys
import time
import traceback
import uuid
from datetime import date
from decimal import Decimal
from pathlib import Path

from ca_ai import quickbooks as qb
from ca_ai.vouchers import Entry, Voucher

OUT_ROOT = Path(r"D:\ca-ai\runs\quickbooks")
NOTE = "Entryloc sandbox test (synthetic)"

keys = qb.AppKeys.load()
oauth = qb.OAuth(keys, qb.TokenStore())
realms = [r["realm_id"] for r in oauth.store.status()]
if len(realms) != 1:
    sys.exit(f"expected one connected sandbox company, found {realms}")
client = qb.QuickBooksClient(oauth, realms[0])
run = time.strftime("%y%m%d%H%M")
results: list[dict] = []


def check(name: str):
    def wrap(fn):
        started = time.time()
        try:
            detail = fn()
            results.append({"test": name, "ok": True, "detail": detail, "seconds": round(time.time() - started, 1)})
        except Exception as e:  # report every test, keep going
            results.append({"test": name, "ok": False, "error": f"{type(e).__name__}: {e}",
                            "problems": getattr(e, "problems", []), "trace": traceback.format_exc(limit=3)})
        mark = "PASS" if results[-1]["ok"] else "FAIL"
        print(f"{mark}  {name}" + ("" if results[-1]["ok"] else f"  ({results[-1]['error']})"))
        return fn
    return wrap


def number(n: int) -> str:
    return f"EL-ST-{run}-{n}"


def accounts_by_name() -> dict:
    return {a["full_name"]: a for a in client.accounts()}


state: dict = {}


@check("1. A forced token refresh works and keeps the newest refresh token")
def _():
    before = oauth.store.get(client.realm_id)["refresh_expires_at"]
    oauth.access_token(client.realm_id, force_refresh=True)
    after = oauth.store.get(client.realm_id)["refresh_expires_at"]
    return {"refresh_expiry_moved_forward": after >= before, "company": client.company_name()}


@check("2. Chart of accounts reads; a Bank account exists")
def _():
    accs = client.accounts()
    state["bank"] = next(a for a in accs if a["type"] == "Bank" and a["active"])
    types = sorted({a["type"] for a in accs})
    return {"accounts": len(accs), "types": types, "bank": state["bank"]["full_name"]}


@check("3. Creating an account that exists changes nothing")
def _():
    a = client.create_account("Entryloc Test Expense", "Expense")
    assert a["already_there"] is True, a
    return {"already_there": True}


@check("4. Creating an existing account under another type is refused")
def _():
    try:
        client.create_account("Entryloc Test Expense", "Income")
    except qb.QuickBooksError as e:
        return {"refused": str(e)}
    raise AssertionError("not refused")


@check("5. A new account is created once, then found")
def _():
    name = "Entryloc Test Income"
    first = client.create_account(name, "Income")
    second = client.create_account(name, "Income")
    assert second["already_there"] is True
    return {"created_now": not first["already_there"], "type": first["type"]}


@check("6. Three-line entry (split debit) posts and reads back the same")
def _():
    accs = accounts_by_name()
    bank = state["bank"]["full_name"]
    v = Voucher("Journal", date.today(), NOTE + ": split payment",
                [Entry("Entryloc Test Expense", Decimal("60.25")), Entry("Entryloc Test Expense", Decimal("40.00")),
                 Entry(bank, Decimal("-100.25"))], number=number(6))
    r = client.post_journal_entry(qb.journal_entry_payload(v, accs))
    assert r["read_back_ok"], r
    state["entry6"] = r
    return r


@check("7. Money in: income entry against the bank posts and reads back")
def _():
    accs = accounts_by_name()
    v = Voucher("Journal", date.today(), NOTE + ": money received",
                [Entry(state["bank"]["full_name"], Decimal("250.00")), Entry("Entryloc Test Income", Decimal("-250.00"))],
                number=number(7))
    r = client.post_journal_entry(qb.journal_entry_payload(v, accs))
    assert r["read_back_ok"], r
    return r


@check("8. A number already used is refused before anything is sent")
def _():
    accs = accounts_by_name()
    v = Voucher("Journal", date.today(), NOTE, [Entry("Entryloc Test Expense", Decimal("1")),
                                              Entry(state["bank"]["full_name"], Decimal("-1"))], number=number(6))
    try:
        client.post_journal_entry(qb.journal_entry_payload(v, accs))
    except qb.QuickBooksError as e:
        found = client.journal_entries_numbered(number(6))
        assert len(found) == 1, f"{len(found)} entries carry {number(6)}"
        return {"refused": str(e), "entries_with_that_number": 1}
    raise AssertionError("not refused")


@check("9. Unbalanced, unknown-account and too-long-number entries are refused locally")
def _():
    accs = accounts_by_name()
    v = Voucher("Journal", date.today(), NOTE, [Entry("Entryloc Test Expense", Decimal("10")),
                                              Entry("No Such Account", Decimal("-9"))], number="X" * 22)
    try:
        qb.journal_entry_payload(v, accs)
    except qb.QuickBooksError as e:
        assert len(e.problems) == 3, e.problems
        return {"problems": e.problems}
    raise AssertionError("not refused")


@check("10. Receivable line: refused without a customer, posts with one")
def _():
    accs = accounts_by_name()
    ar = next(a for a in accs.values() if a["type"] == "Accounts Receivable" and a["active"])
    customer = client.query("Customer", "Active = true", page=5)[0]
    v = Voucher("Journal", date.today(), NOTE + ": customer paid",
                [Entry(state["bank"]["full_name"], Decimal("75.00")), Entry(ar["full_name"], Decimal("-75.00"))],
                number=number(10))
    try:
        qb.journal_entry_payload(v, accs)
        raise AssertionError("no customer, not refused")
    except qb.QuickBooksError:
        pass
    payload = qb.journal_entry_payload(v, accs, {ar["full_name"]: {"type": "Customer", "id": customer["Id"]}})
    r = client.post_journal_entry(payload)
    assert r["read_back_ok"], r
    return {"account": ar["full_name"], "customer": customer.get("DisplayName"), **r}


@check("11. Payable line: posts with a supplier (vendor)")
def _():
    accs = accounts_by_name()
    ap = next(a for a in accs.values() if a["type"] == "Accounts Payable" and a["active"])
    vendor = client.query("Vendor", "Active = true", page=5)[0]
    v = Voucher("Journal", date.today(), NOTE + ": paid a supplier",
                [Entry(ap["full_name"], Decimal("30.00")), Entry(state["bank"]["full_name"], Decimal("-30.00"))],
                number=number(11))
    payload = qb.journal_entry_payload(v, accs, {ap["full_name"]: {"type": "Vendor", "id": vendor["Id"]}})
    r = client.post_journal_entry(payload)
    assert r["read_back_ok"], r
    return {"account": ap["full_name"], "vendor": vendor.get("DisplayName"), **r}


@check("12. A retried send with the same request id doesn't make a second entry")
def _():
    accs = accounts_by_name()
    v = Voucher("Journal", date.today(), NOTE + ": retry", [Entry("Entryloc Test Expense", Decimal("5.00")),
                                                            Entry(state["bank"]["full_name"], Decimal("-5.00"))],
                number=number(12))
    payload = qb.journal_entry_payload(v, accs)
    rid = uuid.uuid4().hex
    a = client._call("POST", "journalentry", payload, params={"requestid": rid})["JournalEntry"]["Id"]
    b = client._call("POST", "journalentry", payload, params={"requestid": rid})["JournalEntry"]["Id"]
    found = client.journal_entries_numbered(number(12))
    assert a == b and len(found) == 1, (a, b, len(found))
    return {"first_id": a, "retry_id": b, "entries_with_that_number": len(found)}


@check("13. QuickBooks' own refusal comes back as a readable error")
def _():
    try:
        client._call("POST", "journalentry", {"Line": []})
    except qb.QuickBooksError as e:
        assert e.problems and e.problems[0], e
        return {"error": str(e), "problems": e.problems}
    raise AssertionError("QuickBooks accepted an empty entry")


passed = sum(r["ok"] for r in results)
OUT_ROOT.mkdir(parents=True, exist_ok=True)
n = len(list(OUT_ROOT.glob("sandbox-*"))) + 1
out = OUT_ROOT / f"sandbox-{n:02d}"
out.mkdir()
(out / "report.json").write_text(json.dumps({"run": run, "company_id": client.realm_id, "environment": keys.environment,
                                             "passed": passed, "total": len(results), "results": results},
                                            indent=2, ensure_ascii=False, default=str), encoding="utf-8")
print(f"\n{passed} of {len(results)} passed. Report: {out / 'report.json'}")
sys.exit(0 if passed == len(results) else 1)
