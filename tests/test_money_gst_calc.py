from decimal import Decimal

import pytest

from ca_ai.calculator import CalcError, calculate, evaluate
from ca_ai.gst import (check_gstin, check_invoice_math, gstin_check_char, is_intra_state, split_inclusive,
                       tax_on)
from ca_ai.money import format_inr, round_to, to_money


@pytest.mark.parametrize("text, expected", [
    ("1,18,000.00", "118000.00"), ("₹ 4,320", "4320.00"), ("Rs. 17.70", "17.70"), ("INR 799", "799.00"),
    ("(250.00)", "-250.00"), ("250.00-", "-250.00"), ("-1,245", "-1245.00"), (4320.0, "4320.00"),
    (Decimal("0.005"), "0.01"), (42000, "42000.00"),
])
def test_to_money(text, expected):
    assert to_money(text) == Decimal(expected)


@pytest.mark.parametrize("bad", ["", "abc", "1.2.3", None, True, "NaN"])
def test_to_money_rejects(bad):
    with pytest.raises(ValueError):
        to_money(bad)


def test_format_inr():
    assert format_inr("118000") == "1,18,000.00"
    assert format_inr("1781520.57") == "17,81,520.57"
    assert format_inr("999") == "999.00"
    assert format_inr("100000000") == "10,00,00,000.00"
    assert format_inr("-4320", symbol=True) == "-₹4,320.00"


def test_round_to():
    assert round_to("2449.50") == Decimal("2450.00")
    assert round_to("2444.99", "10") == Decimal("2440.00")


def test_valid_gstin():
    r = check_gstin("27AAPFU0939F1ZV")
    assert r.valid and r.state == "Maharashtra" and r.pan == "AAPFU0939F"


def test_gstin_typo_is_caught():
    r = check_gstin("27AAPFU0939F1ZW")
    assert not r.valid and "check character" in r.problems[0]


def test_gstin_bad_format():
    assert not check_gstin("27AAPFU0939").valid


def test_gstin_check_character_round_trip():
    first14 = "24AAPFG1357Q1Z"
    assert check_gstin(first14 + gstin_check_char(first14)).valid


def test_split_inclusive():
    assert split_inclusive("1,18,000", 18) == (Decimal("100000.00"), Decimal("18000.00"))


def test_tax_inter_and_intra_state():
    inter = tax_on("75250", "18", intra_state=False)
    assert inter.igst == Decimal("13545.00") and inter.cgst == 0 and inter.invoice_total == Decimal("88795.00")
    intra = tax_on("8000", "5", intra_state=True)
    assert intra.cgst == intra.sgst == Decimal("200.00") and intra.invoice_total == Decimal("8400.00")


def test_is_intra_state():
    assert is_intra_state("27AAPFU0939F1ZV", "27")
    assert not is_intra_state("24AAPFG1357Q1Z9", "27")


def test_invoice_math():
    assert check_invoice_math(50000, 4500, 4500, 0, 59000) == []
    assert any("one or the other" in p for p in check_invoice_math(50000, 4500, 4500, 9000, 68000))
    assert any("doesn't equal" in p for p in check_invoice_math(50000, 4500, 4500, 0, 60000))


def test_calculator_exact():
    assert evaluate("118000/1.18") == Decimal("100000")
    assert calculate("₹1,18,000 - 1,00,000")["result"] == "18000.00"
    assert calculate("245000 * 1%")["result"] == "2450.00"


def test_calculator_long_sum_that_both_models_got_wrong():
    expr = ("118000.00 + 4320.00 + 52500.00 + 26850.00 + 7999.50 + 1250.75 + 340000.00 + 18600.00"
            " + 945321.25 + 12.40 + 200000.00 + 66666.67")
    assert calculate(expr)["result"] == "1781520.57"


@pytest.mark.parametrize("bad", ["__import__('os')", "2**10", "abs(-1)", "1/0", "", "x+1", "1 if 1 else 2"])
def test_calculator_rejects_anything_but_arithmetic(bad):
    with pytest.raises(CalcError):
        evaluate(bad)
