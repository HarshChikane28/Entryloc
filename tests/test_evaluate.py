from ca_ai.evaluate import default_bank_ledger, evaluate, load_golden

from conftest import LEDGERS, FakeLLM, keyword_mapper

BANK_LINES = """date,narration,debit,credit,correct_ledger,notes
2026-10-01,NEFT-SHAH METALS-INV 2231,118000,,Shah Metals (Sundry Creditors),
2026-10-02,NEFT-SHAH METALS-INV 2290,59000,,Shah Metals (Sundry Creditors),
2026-10-31,UPI-STATE POWER-ELEC BILL,4320,,Electricity Charges,
2026-10-31,UPI-MOBILE PREPAID RECHARGE-OFFICE,799,,Telephone Expenses,
2026-10-31,UPI/629912345678/PAYTM QR,850,,ASK CA,narration doesn't say
"""


def golden_folder(tmp_path):
    (tmp_path / "ledgers.csv").write_text("ledger,group\n" + "\n".join(f"{l.name},{l.group}" for l in LEDGERS), encoding="utf-8")
    (tmp_path / "bank_lines.csv").write_text(BANK_LINES, encoding="utf-8")
    (tmp_path / "bank_lines_TEMPLATE.csv").write_text("date,narration,debit,credit,correct_ledger\n2026-10-01,X,1,,Cash\n", encoding="utf-8")
    return tmp_path


def test_scores_and_teaching(tmp_path):
    ledgers, lines = load_golden(golden_folder(tmp_path))
    assert len(lines) == 5  # the TEMPLATE file is ignored
    bank = default_bank_ledger(ledgers)
    assert bank == "HDFC Bank"
    llm = FakeLLM(keyword_mapper({"ELEC": "Electricity Charges", "OFFICE": "Office Expenses"}))

    plain = evaluate(llm, ledgers, lines, bank).summary()
    assert plain["counts"] == {"deferred": 2, "correct": 1, "wrong": 1, "asked_correctly": 1}
    assert plain["accuracy_pct"] == 40.0 and plain["wrong_pct"] == 20.0

    taught = evaluate(llm, ledgers, lines, bank, learn=True).summary()
    assert taught["counts"]["correct"] == 2  # the second Shah Metals line is mapped by the rule the first one taught
    assert taught["by_source"]["rule"] == 1
