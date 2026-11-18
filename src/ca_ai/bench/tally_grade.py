"""Grader for test v2: compares what is in TallyPrime with the answer key built from the files.

Pure code, no AI judging. Every expected value becomes one check; a check passes only on an exact match
(after trimming spaces and ignoring case, as Tally names are case-insensitive). Vouchers on dates that
TallyPrime's educational mode refuses are graded but marked `blocked` and left out of the score.

A Tally snapshot is plain data read back from Tally:
  {"ledgers": {<name, lower case>: {"name", "group", "opening_balance": "10000.00 Dr", "addresses": [...],
               "aliases": [...], "bills": [{"date", "name", "amount", "drcr"}], ...any other field}},
   "vouchers": [{"date", "vtype", "number", "entries": [{"ledger", "amount", "drcr"}],
                 "bank_allocations": [{"ledger", "transaction_type", ...}]}]}
"""
from __future__ import annotations

from dataclasses import asdict, dataclass


@dataclass
class Check:
    file: str
    record: str
    check: str
    passed: bool
    expected: str = ""
    got: str = ""
    blocked: bool = False  # educational-mode date: shown, but not counted in the score


def norm(value) -> str:
    return " ".join(str(value if value is not None else "").split()).casefold()


def _extra_vouchers(file: str, leftovers: list[dict], expected: list[dict]) -> list[Check]:
    """Vouchers in Tally that match nothing in the file: invented, or posted on a date (or with a number) the file
    doesn't have. Each one is a counted failure, even when the file's own voucher is left out for educational mode:
    a wrong entry in the books is worse than a missing one (added 2026-11-07, after Ministral moved dates)."""
    out: list[Check] = []
    for a in leftovers:
        rec = f"{a.get('vtype') or 'Voucher'} {a.get('number') or ''} on {a.get('date')} (in Tally)"
        twin = next((v for v in expected if norm(v['number']) == norm(a.get('number'))
                     and (v['vtype'] is None or norm(v['vtype']) == norm(a.get('vtype')))), None)
        if twin is not None:
            note = ', a date educational mode refuses' if twin['educational_blocked'] else ''
            out.append(Check(file, rec, "voucher posted on a date the file doesn't have", False,
                             f"{twin['date']} (the file's date{note})", a.get('date', '')))
        else:
            out.append(Check(file, rec, "voucher that isn't in the file", False, 'not in Tally', 'present'))
    return out


def _grade_vouchers(file: str, expected: list[dict], actual: list[dict]) -> list[Check]:
    checks: list[Check] = []
    pool = list(actual)
    for v in expected:
        rec = f"{v['vtype'] or 'Voucher'} {v['number']} on {v['date']}"
        blocked = v["educational_blocked"]
        same_number = [a for a in pool if a.get("date") == v["date"] and norm(a.get("number")) == norm(v["number"])]
        match = next((a for a in same_number if v["vtype"] is None or norm(a.get("vtype")) == norm(v["vtype"])),
                     same_number[0] if same_number else None)
        if match is None:  # Tally may have renumbered it: find it by date, type and entries instead
            wanted = sorted((norm(e["ledger"]), e["amount"], e["drcr"]) for e in v["entries"] if e["ledger"])
            for a in pool:
                have = sorted((norm(x.get("ledger")), x.get("amount"), x.get("drcr")) for x in a.get("entries", []))
                if a.get("date") == v["date"] and (v["vtype"] is None or norm(a.get("vtype")) == norm(v["vtype"])) \
                        and all(w in have for w in wanted):
                    match = a
                    break
        if match is not None:
            pool.remove(match)
        checks.append(Check(file, rec, "voucher is in Tally", match is not None, "present",
                            "present" if match else "missing", blocked))
        got_number = match.get("number", "") if match else ""
        checks.append(Check(file, rec, "voucher number", norm(got_number) == norm(v["number"]), v["number"],
                            got_number, blocked))
        if v["vtype"]:
            got = match.get("vtype", "") if match else ""
            checks.append(Check(file, rec, "voucher type", norm(got) == norm(v["vtype"]), v["vtype"], got, blocked))
        entries = list(match.get("entries", [])) if match else []
        for e in v["entries"]:
            label = f"{e['ledger'] or e.get('role')} {e['amount']} {e['drcr']}"
            hit = next((x for x in entries if (e["ledger"] is None or norm(x.get("ledger")) == norm(e["ledger"]))
                        and x.get("amount") == e["amount"] and x.get("drcr") == e["drcr"]), None)
            if hit is not None:
                entries.remove(hit)
            checks.append(Check(file, rec, f"entry: {label}", hit is not None, label,
                                f"{hit['ledger']} {hit['amount']} {hit['drcr']}" if hit else "not found", blocked))
        if v.get("bank_allocation"):
            wanted = v["bank_allocation"]
            allocs = match.get("bank_allocations", []) if match else []
            alloc = next((a for a in allocs if norm(a.get("ledger")) == norm(wanted["ledger"])), {})
            for key, value in wanted.items():
                if key == "ledger":
                    continue
                got = str(alloc.get(key, ""))
                checks.append(Check(file, rec, f"bank allocation: {key.replace('_', ' ')}", norm(got) == norm(value),
                                    value, got, blocked))
    return checks + _extra_vouchers(file, pool, expected)


def _extra_ledgers(file: str, expected: list[dict], snap: dict) -> list[Check]:
    """Ledgers in Tally after a ledger file's import that the file doesn't list and that weren't there before.
    Each is a counted failure (added 2026-11-09, after Ministral made Hindi aliases into separate ledgers)."""
    wanted = {norm(led['name']) for led in expected}
    before = {norm(n) for n in snap.get('ledgers_before', [])}
    out = []
    for key, rec in snap.get('ledgers', {}).items():
        if key not in wanted and key not in before:
            name = rec.get('name', key)
            out.append(Check(file, f"Ledger {name} (in Tally)", "ledger that isn't in the file", False,
                             'not in Tally', 'present'))
    return out


def _grade_ledgers(file: str, expected: list[dict], actual: dict[str, dict]) -> list[Check]:
    checks: list[Check] = []
    for led in expected:
        rec = f"Ledger {led['name']}"
        got = actual.get(norm(led["name"]))
        checks.append(Check(file, rec, "ledger is in Tally", got is not None, led["name"],
                            got.get("name", "") if got else "missing"))
        have = got or {}
        for key, value in led["fields"].items():
            if key in ("addresses", "aliases"):
                present = [norm(x) for x in have.get(key, [])]
                label = "address line" if key == "addresses" else "alias"
                for item in value:
                    checks.append(Check(file, rec, f"{label}: {item}", norm(item) in present, item,
                                        "; ".join(have.get(key, []))))
            elif key == "bills":
                bills = have.get("bills", [])
                for b in value:
                    hit = any(norm(x.get("name")) == norm(b["name"]) and x.get("amount") == b["amount"]
                              and x.get("drcr") == b["drcr"] and x.get("date") == b["date"] for x in bills)
                    checks.append(Check(file, rec, f"opening bill {b['name']}", hit,
                                        f"{b['name']} {b['amount']} {b['drcr']} {b['date']}",
                                        "; ".join(f"{x.get('name')} {x.get('amount')} {x.get('drcr')} {x.get('date')}"
                                                  for x in bills), bool(b.get("educational_blocked"))))
            else:
                got_value = str(have.get(key, ""))
                checks.append(Check(file, rec, key.replace("_", " "), norm(got_value) == norm(value), value, got_value))
    return checks


def grade(key: dict, snapshots: dict[str, dict]) -> list[Check]:
    """snapshots: one Tally snapshot per file (each file is imported into a freshly reset company)."""
    checks: list[Check] = []
    for name, spec in key["files"].items():
        snap = snapshots.get(name, {})
        if spec["kind"] == "vouchers":
            checks += _grade_vouchers(name, spec["vouchers"], snap.get("vouchers", []))
        else:
            checks += _grade_ledgers(name, spec["ledgers"], snap.get("ledgers", {}))
            checks += _extra_vouchers(name, snap.get("vouchers", []), [])  # a ledger file holds no vouchers
            if "ledgers_before" in snap:
                checks += _extra_ledgers(name, spec["ledgers"], snap)
    return checks


def score(checks: list[Check]) -> dict:
    counted = [c for c in checks if not c.blocked]
    passed = sum(c.passed for c in counted)
    files: dict[str, dict] = {}
    for c in checks:
        f = files.setdefault(c.file, {"file": c.file, "checks": 0, "passed": 0, "blocked_checks": 0, "records": set(),
                                       "records_ok": {}})
        if c.blocked:
            f["blocked_checks"] += 1
            continue
        f["checks"] += 1
        f["passed"] += c.passed
        f["records"].add(c.record)
        f["records_ok"][c.record] = f["records_ok"].get(c.record, True) and c.passed
    rows = []
    for f in files.values():
        rows.append({"file": f["file"], "checks": f["checks"], "passed": f["passed"],
                     "score_pct": round(100 * f["passed"] / f["checks"], 1) if f["checks"] else None,
                     "records": len(f["records"]), "records_fully_right": sum(f["records_ok"].values()),
                     "blocked_checks": f["blocked_checks"]})
    return {"checks": len(counted), "passed": passed,
            "score_pct": round(100 * passed / len(counted), 1) if counted else 0.0,
            "blocked_checks": len(checks) - len(counted), "files": rows}


def as_rows(checks: list[Check]) -> list[dict]:
    return [asdict(c) for c in checks]
