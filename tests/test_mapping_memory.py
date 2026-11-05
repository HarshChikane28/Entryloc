import json
from datetime import date
from decimal import Decimal

import pytest

from ca_ai.mapping import ASK_CA, LedgerMapper
from ca_ai.memory import Memory, narration_key
from ca_ai.money import to_money
from ca_ai.statements import StatementLine
from ca_ai.store import Store

from conftest import LEDGERS, FakeLLM, keyword_mapper


@pytest.fixture
def memory_and_company(tmp_path):
    store = Store(tmp_path / "db.sqlite3")
    company = store.create_company("Example Traders Pvt Ltd", "Example Traders Pvt Ltd", "Example Traders Pvt Ltd (Shadow)")
    store.set_ledgers(company.id, LEDGERS)
    return Memory(store), company.id


def line(narration, debit="0", credit="0", n=1):
    return StatementLine(n, date(2026, 10, 1), narration, to_money(debit), to_money(credit))


def mapper(llm, memory, cid):
    return LedgerMapper(llm, memory, cid, "Example Traders Pvt Ltd", LEDGERS, "HDFC Bank")


def test_model_mappings_are_always_flagged_for_review(memory_and_company):
    memory, cid = memory_and_company
    llm = FakeLLM(keyword_mapper({"ELEC": "Electricity Charges"}))
    m = mapper(llm, memory, cid).map_line(line("UPI-STATE POWER-ELEC BILL", debit="4320"))
    assert (m.ledger, m.source, m.needs_review) == ("Electricity Charges", "model", True)
    enum = llm.calls[0]["schema"]["properties"]["ledger"]["enum"]
    assert "HDFC Bank" not in enum and ASK_CA in enum  # can't book a line to its own bank account


def test_the_model_can_ask_the_ca(memory_and_company):
    memory, cid = memory_and_company
    m = mapper(FakeLLM(keyword_mapper({})), memory, cid).map_line(line("UPI/6299/PAYTM QR", debit="850"))
    assert m.ledger is None and m.needs_review and "not clear" in m.reason


def test_an_answer_outside_the_ledger_list_is_rejected(memory_and_company):
    memory, cid = memory_and_company
    llm = FakeLLM(lambda *_: {"ledger": "Power Bill", "reason": "electricity"})
    m = mapper(llm, memory, cid).map_line(line("UPI-STATE POWER-ELEC BILL", debit="4320"))
    assert m.ledger is None and "isn't in the ledger list" in m.reason


def test_a_ca_decision_becomes_a_rule_and_the_model_is_not_asked_again(memory_and_company):
    memory, cid = memory_and_company
    update = memory.learn(cid, "NEFT-SHAH METALS-INV 2231", "Dr", Decimal("118000"),
                          "Shah Metals (Sundry Creditors)", None, "CA Mehta")
    assert update.status == "active"

    def must_not_be_called(*_):
        raise AssertionError("the model should not be asked")

    m = mapper(FakeLLM(must_not_be_called), memory, cid).map_line(line("NEFT-SHAH METALS-INV 2290", debit="59000"))
    assert (m.ledger, m.source, m.needs_review) == ("Shah Metals (Sundry Creditors)", "rule", False)


def test_conflicting_decisions_switch_the_rule_off(memory_and_company):
    memory, cid = memory_and_company
    memory.learn(cid, "UPI-PAYTM QR-1234", "Dr", Decimal("500"), "Office Expenses", None, "CA")
    update = memory.learn(cid, "UPI-PAYTM QR-9876", "Dr", Decimal("800"), "Telephone Expenses", "Office Expenses", "CA")
    assert update.status == "conflict"
    assert memory.rule_for(cid, "UPI-PAYTM QR-5555", "Dr") is None


def test_similar_past_decisions_are_shown_to_the_model(memory_and_company):
    memory, cid = memory_and_company
    memory.learn(cid, "UPI-MOBILE PREPAID RECHARGE-OFFICE", "Dr", Decimal("799"), "Telephone Expenses",
                 "Office Expenses", "CA Mehta")
    llm = FakeLLM(lambda *_: {"ledger": "Telephone Expenses", "reason": "like the CA's earlier decision"})
    m = mapper(llm, memory, cid).map_line(line("UPI-MOBILE POSTPAID BILL-OFFICE", debit="999"))
    prompt = llm.calls[0]["messages"][-1]["content"]
    assert "UPI-MOBILE PREPAID RECHARGE-OFFICE" in prompt and "Telephone Expenses" in prompt
    assert m.ledger == "Telephone Expenses" and m.examples


def test_the_system_prompt_is_the_same_for_every_line(memory_and_company):
    """Ollama reuses its cache of an unchanged prompt, which made Ministral ~3x faster in the 2026-11-05 test."""
    memory, cid = memory_and_company
    llm = FakeLLM(keyword_mapper({}))
    m = mapper(llm, memory, cid)
    m.map_line(line("UPI-STATE POWER-ELEC BILL", debit="4320"))
    m.map_line(line("ATM WDL-ANDHERI W", debit="10000", n=2))
    assert llm.calls[0]["messages"][0] == llm.calls[1]["messages"][0]


def test_narration_key_ignores_numbers():
    assert narration_key("NEFT-SHAH METALS-INV 2231") == narration_key("NEFT-SHAH METALS-INV 0457") == "NEFT SHAH METALS INV #"


def test_fine_tuning_export(memory_and_company):
    memory, cid = memory_and_company
    memory.learn(cid, "ATM WDL-ANDHERI W", "Dr", Decimal("10000"), "Cash", None, "CA")
    memory.learn(cid, "INT CR-SB INTEREST Q2", "Cr", Decimal("1245"), "Ravi Textiles (Sundry Debtors)", None, "CA", note="test note")
    rows = [json.loads(r) for r in memory.export_finetune(cid, "Example Traders Pvt Ltd", LEDGERS, "HDFC Bank").splitlines()]
    assert len(rows) == 2
    assert [m["role"] for m in rows[0]["messages"]] == ["system", "user", "assistant"]
    assert json.loads(rows[0]["messages"][2]["content"])["ledger"] == "Cash"
    assert json.loads(rows[1]["messages"][2]["content"])["reason"] == "test note"
