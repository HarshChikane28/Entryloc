from datetime import date
from decimal import Decimal

import pytest
from jt_helpers import D, ds, jr

from ca_ai.journals.fingerprint import input_fingerprint, results_fingerprint
from ca_ai.journals.model import Journal, presence_capability, population
from ca_ai.money import parse_amount, parse_amount_checked


@pytest.mark.parametrize("text,expected", [
    ("£1,234.50", "1234.50"), ("$ 99", "99.00"), ("€12.5", "12.50"), ("₹ 1,00,000.00", "100000.00"),
    ("GBP 10", "10.00"), ("USD 7.10", "7.10"), ("EUR 3", "3.00"), ("Rs. 17.70", "17.70"), ("(1,234.50)", "-1234.50"),
    ("250.00-", "-250.00"), ("-£5", "-5.00"), ("+7", "7.00"), (3, "3.00"), (2.5, "2.50"), (Decimal("1.005"), "1.01"),
    ("0.005", "0.01"), ("-0.004", "0.00"), (1234.5600000000001, "1234.56"),
])
def test_parse_amount(text, expected):
    assert parse_amount(text) == Decimal(expected)
    assert str(parse_amount(text)) == str(Decimal(expected))


def test_parse_amount_flags_rounding_and_never_negative_zero():
    assert parse_amount_checked("1.234") == (Decimal("1.23"), True)
    assert parse_amount_checked("1.23") == (Decimal("1.23"), False)
    assert str(parse_amount("-0.001")) == "0.00"


@pytest.mark.parametrize("bad", ["1.234,56", "1234,56", "abc", "", True, "1,5", "NaN", "Infinity"])
def test_parse_amount_refuses_unclear(bad):
    with pytest.raises(ValueError):
        parse_amount(bad)


def test_journal_value_and_balance():
    j = jr("a", date(2026, 1, 1), [("6100", "10.10"), ("1000", "-10.10")])
    assert j.value == D("10.10") and j.balanced
    j2 = jr("b", date(2026, 1, 1), [("6100", "0.1"), ("6100", "0.2"), ("1000", "-0.3")])
    assert j2.balanced  # exact decimal arithmetic
    assert not jr("c", date(2026, 1, 1), [("6100", "10.00"), ("1000", "-9.99")]).balanced


def test_population_leaves_out_cancelled_and_optional():
    js = [jr("a", date(2026, 1, 1), [("6100", 1), ("1000", -1)]),
          jr("b", date(2026, 1, 1), [("6100", 1), ("1000", -1)], flags=("cancelled",)),
          jr("c", date(2026, 1, 1), [("6100", 1), ("1000", -1)], flags=("optional",)),
          jr("d", date(2026, 1, 1), [("6100", 1), ("1000", -1)], flags=("post_dated",))]
    assert [j.key for j in population(js)] == ["a", "d"]
    assert len(population(js, include_flagged=True)) == 4


def test_presence_capability_thresholds():
    assert presence_capability(95, 100) == "yes"
    assert presence_capability(94, 100) == "partial"
    assert presence_capability(5, 100) == "partial"
    assert presence_capability(4, 100) == "no"
    assert presence_capability(0, 0, True) == "yes" and presence_capability(0, 0, False) == "no"


def test_input_fingerprint_is_stable_order_independent_and_sensitive():
    a = jr("a", date(2026, 1, 1), [("6100", 5), ("1000", -5)])
    b = jr("b", date(2026, 1, 2), [("6100", 7), ("1000", -7)])
    f1 = input_fingerprint(ds([a, b]))
    assert f1 == input_fingerprint(ds([b, a]))
    assert len(f1) == 64
    c = jr("b", date(2026, 1, 2), [("6100", "7.01"), ("1000", "-7.01")])
    assert input_fingerprint(ds([a, c])) != f1
    assert input_fingerprint(ds([a, b], start=date(2025, 4, 2))) != f1


def test_results_fingerprint_ignores_order_of_exceptions_but_not_content():
    base = dict(rules_version="jt-1", params={"x": 1}, classes={"a": "cash"}, completeness={"status": "complete"})
    t1 = [{"id": "JT01", "status": "run", "population_count": 2, "population_value": "5.00",
           "exceptions": [("a", {"f": "1"}), ("b", {"f": "2"})]}]
    t2 = [{**t1[0], "exceptions": [("b", {"f": "2"}), ("a", {"f": "1"})]}]
    t3 = [{**t1[0], "exceptions": [("a", {"f": "1"})]}]
    assert results_fingerprint(tests=t1, **base) == results_fingerprint(tests=t2, **base)
    assert results_fingerprint(tests=t1, **base) != results_fingerprint(tests=t3, **base)
    assert results_fingerprint(tests=t1, **{**base, "params": {"x": 2}}) != results_fingerprint(tests=t1, **base)
