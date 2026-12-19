from datetime import date
from decimal import Decimal

import pytest
from jt_helpers import ACCTS, D, ds, jr, tb_for

from ca_ai.journals.completeness import check_completeness, roll_forward
from ca_ai.journals.model import Account, TBRow

J = [jr("a", date(2025, 6, 2), [("6100", "100.00"), ("1000", "-100.00")]),
     jr("b", date(2025, 7, 2), [("1100", "50.00"), ("4000", "-50.00")])]


def test_ties_when_tb_matches():
    c = check_completeness(ds(J, tb=tb_for(J)))
    assert c.status == "complete" and c.reasons == [] and c.accounts_differ == 0 and c.journals_unbalanced == 0
    assert c.debit_total == c.credit_total == D("150.00")


def test_opening_balances_are_used():
    op = {"1000": "500", "3000x": "0", "2100": "-500"}
    tb = tb_for(J, openings=op)
    assert check_completeness(ds(J, tb=tb)).status == "complete"


def test_account_difference_is_reported_with_sign():
    tb = tb_for(J)
    tb[[t.account for t in tb].index("6100")].closing += D("1.00")
    tb[[t.account for t in tb].index("2100")].closing -= D("1.00")
    c = check_completeness(ds(J, tb=tb))
    assert c.status == "not_complete" and c.accounts_differ == 2 and c.total_abs_diff == D("2.00")
    row = next(r for r in c.accounts if r.account == "6100")
    assert row.diff == D("1.00") and not row.ties  # diff = client TB - rebuilt
    assert "2 account(s) don't tie" in c.reasons[0]


def test_account_in_journals_but_not_in_tb():
    tb = [t for t in tb_for(J) if t.account != "4000"]
    c = check_completeness(ds(J, tb=tb))
    assert c.status == "not_complete" and c.accounts_not_in_tb == 1
    assert any("not in the client's trial balance" in r for r in c.reasons)
    assert next(r for r in c.accounts if r.account == "4000").in_tb is False


def test_tb_account_with_movement_but_no_lines_is_caught():
    tb = tb_for(J) + [TBRow("2900", D("0.00"), D("25.00"))]
    c = check_completeness(ds(J, tb=tb))
    assert c.accounts_differ >= 1 and next(r for r in c.accounts if r.account == "2900").diff == D("25.00")


def test_tb_that_does_not_balance():
    tb = tb_for(J)
    tb[0].closing += D("3.00")
    tb[0].opening += D("3.00")
    c = check_completeness(ds(J, tb=tb))
    assert any("doesn't balance at the start" in r for r in c.reasons) and c.status == "not_complete"


def test_unbalanced_journal_makes_it_not_complete():
    bad = [jr("u", date(2025, 6, 2), [("6100", "100.00"), ("1000", "-99.94")])]
    c = check_completeness(ds(bad, tb=tb_for(bad)))
    assert c.status == "not_complete" and c.journals_unbalanced == 1
    assert any("debits exceed credits by 0.06" in r for r in c.reasons)


def test_rejected_rows_force_not_complete():
    c = check_completeness(ds(J, tb=tb_for(J), rejected_total=3))
    assert c.status == "not_complete" and any("3 row(s) couldn't be read" in r for r in c.reasons)


def test_no_tb_is_not_checked_and_no_openings_too():
    c = check_completeness(ds(J, tb=None))
    assert c.status == "not_checked" and "no trial balance" in c.reasons[0]
    tb = [TBRow(t.account, None, t.closing) for t in tb_for(J)]
    c2 = check_completeness(ds(J, tb=tb))
    assert c2.status == "not_checked" and "no opening balances" in c2.reasons[0]
    bad = [jr("u", date(2025, 6, 2), [("6100", "100.00"), ("1000", "-99.00")])]
    assert check_completeness(ds(bad, tb=None)).status == "not_complete"  # unbalanced journals beat "not checked"


def test_tolerance():
    tb = tb_for(J)
    tb[0].closing += D("0.01")
    tb[1].closing -= D("0.01")
    assert check_completeness(ds(J, tb=tb), D("0.00")).status == "not_complete"
    assert check_completeness(ds(J, tb=tb), D("0.01")).status == "complete"
    with pytest.raises(ValueError):
        check_completeness(ds(J, tb=tb), D("1.01"))
    with pytest.raises(ValueError):
        check_completeness(ds(J, tb=tb), D("-0.01"))


def test_decimal_exactness_point_one_plus_point_two():
    js = [jr("x", date(2025, 6, 2), [("6100", "0.1"), ("6100", "0.2"), ("1000", "-0.3")])]
    assert check_completeness(ds(js, tb=tb_for(js))).status == "complete"


def test_cancelled_and_optional_are_left_out_and_counted():
    js = J + [jr("c", date(2025, 8, 1), [("6100", "9.00"), ("1000", "-9.00")], flags=("cancelled",)),
              jr("o", date(2025, 8, 1), [("6100", "7.00"), ("1000", "-7.00")], flags=("optional",))]
    c = check_completeness(ds(js, tb=tb_for(J)))
    assert c.status == "complete" and c.excluded_flagged == 2


def test_empty_books_with_zero_tb_are_complete():
    c = check_completeness(ds([], tb=tb_for([])))
    assert c.status == "complete" and c.accounts_total == len(ACCTS)


def test_summary_is_json_friendly():
    import json
    json.dumps(check_completeness(ds(J, tb=tb_for(J))).summary())


# ---- roll-forward (Tally and QuickBooks give the balance the day before the period starts)
RF_ACCTS = {**ACCTS, "3100": Account("3100", "Retained Earnings", "3100", "", "equity")}


def test_roll_forward_moves_profit_into_retained_earnings_at_fy_start():
    rows = [TBRow("1000", D("1000"), D("1100")), TBRow("4000", D("-300"), D("-350")), TBRow("6100", D("120"), D("150")),
            TBRow("3100", D("-820"), D("-820"))]
    out, problems = roll_forward(rows, RF_ACCTS, "3100", True)
    by = {r.account: r for r in out}
    assert by["4000"].opening == 0 and by["6100"].opening == 0 and problems == []
    assert by["3100"].opening == D("-820") + D("-300") + D("120")
    assert sum(r.opening for r in out) == 0
    assert by["4000"].closing == D("-350")  # closing untouched


def test_roll_forward_not_applied_mid_year():
    rows = [TBRow("4000", D("-300"), D("-350")), TBRow("3100", D("300"), D("300"))]
    out, _ = roll_forward(rows, RF_ACCTS, "3100", False)
    assert out == rows


def test_roll_forward_without_retained_earnings_account_says_so():
    rows = [TBRow("4000", D("-300"), D("-350")), TBRow("6100", D("100"), D("120"))]
    out, problems = roll_forward(rows, RF_ACCTS, None, True)
    assert out == rows and "no retained-earnings account" in problems[0]
