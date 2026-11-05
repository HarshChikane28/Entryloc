import json
from decimal import Decimal

from ca_ai.audit import AuditLog


def test_chain_verifies_and_continues_after_reopening(tmp_path):
    path = tmp_path / "audit.jsonl"
    log = AuditLog(path)
    log.append("system", "statement_imported", {"lines": 4})
    log.append("ai", "line_mapped", {"amount": Decimal("4320.00")})
    reopened = AuditLog(path)
    entry = reopened.append("ca:Mehta", "line_reviewed", {})
    assert entry["seq"] == 3
    assert reopened.verify() == (True, [])
    assert reopened.entries()[1]["details"]["amount"] == "4320.00"


def test_editing_an_entry_is_detected(tmp_path):
    path = tmp_path / "audit.jsonl"
    log = AuditLog(path)
    for i in range(3):
        log.append("system", "step", {"i": i})
    lines = path.read_text(encoding="utf-8").splitlines()
    entry = json.loads(lines[1])
    entry["details"]["i"] = 99
    lines[1] = json.dumps(entry)
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    ok, problems = AuditLog(path).verify()
    assert not ok and any("entry 2: contents changed" in p for p in problems)


def test_deleting_an_entry_is_detected(tmp_path):
    path = tmp_path / "audit.jsonl"
    log = AuditLog(path)
    for i in range(3):
        log.append("system", "step", {"i": i})
    lines = path.read_text(encoding="utf-8").splitlines()
    path.write_text("\n".join([lines[0], lines[2]]) + "\n", encoding="utf-8")
    ok, problems = AuditLog(path).verify()
    assert not ok and any("chain broken" in p for p in problems)
