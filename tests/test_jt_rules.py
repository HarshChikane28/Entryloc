from datetime import date, timedelta
from decimal import Decimal

import pytest
from jt_helpers import ACCTS, D, ds, jr

from ca_ai.journals import rules
from ca_ai.journals.model import JournalFileError, Account
from ca_ai.journals.rules import default_params, run_tests, validate_params

START, END = date(2025, 4, 1), date(2026, 3, 31)


def P(**over):
    return validate_params(over, {**default_params("uk", START, END), "large_amount": "50000"}) if over else \
        {**default_params("uk", START, END), "large_amount": "50000"}


def run(js, params=None, **kw):
    out = {r.id: r for r in run_tests(ds(js, **kw), params or P())}
    return out


def keys(res):
    return [e.journal_key for e in res.exceptions]


def simple(key, d=date(2025, 6, 3), amt="123.45", **kw):
    return jr(key, d, [("6100", amt), ("1000", "-" + amt)], **kw)


def test_catalogue_has_18_tests_in_order():
    cat = rules.catalogue()
    assert [t["id"] for t in cat] == [f"JT{n:02d}" for n in range(1, 19)]
    assert all(t["definition"] and "parameters" in t for t in cat)
    assert rules.RULES_VERSION == "jt-2"


def test_zero_journals_every_test_runs_with_empty_population():
    res = run([])
    for r in res.values():
        assert r.status == "run" and r.population_count == 0 and r.exception_count == 0, r.id


def test_one_journal():
    res = run([simple("a")])
    assert res["JT01"].population_count == 1 and res["JT01"].exception_count == 0
    assert run([simple("a", number="SI-0001")])["JT16"].population_count == 1


# ---- JT01
def test_jt01_unbalanced_exact_to_the_penny():
    bad = jr("u", date(2025, 6, 3), [("6100", "100.00"), ("1000", "-99.99")])
    ok = simple("ok")
    r = run([bad, ok])["JT01"]
    assert keys(r) == ["u"] and r.exceptions[0].facts == {"debits": "100.00", "credits": "99.99", "difference": "0.01"}


# ---- JT02 / JT03 and the date basis
def test_jt02_weekends_and_uk_vs_india_defaults():
    sat, sun, fri = simple("sat", date(2025, 6, 14)), simple("sun", date(2025, 6, 15)), simple("fri", date(2025, 6, 13))
    assert keys(run([sat, sun, fri])["JT02"]) == ["sat", "sun"]
    p = {**P(), **validate_params({}, {}), "weekend_days": default_params("india")["weekend_days"]}
    assert keys(run([sat, sun, fri], p)["JT02"]) == ["sun"]
    f = run([sat], caps={"entry_date": "no"})["JT02"].exceptions[0].facts
    assert f == {"basis_date": "2025-06-14", "weekday": "Saturday", "basis": "posting date"}


def test_date_basis_auto_uses_entry_date_when_books_have_it():
    j = simple("a", date(2025, 6, 13), entry=date(2025, 6, 14))  # posted Friday, entered Saturday
    assert keys(run([j])["JT02"]) == ["a"] and run([j])["JT02"].basis == "entry date"
    assert keys(run([j], P(date_basis="posting"))["JT02"]) == []
    assert run([j], caps={"entry_date": "no"})["JT02"].basis == "posting date"
    assert keys(run([j], caps={"entry_date": "no"})["JT02"]) == []


def test_jt03_holidays_and_needs_parameter():
    xmas = simple("x", date(2025, 12, 25))
    assert keys(run([xmas])["JT03"]) == ["x"]
    r = run([xmas], P(holidays=[]))["JT03"]
    assert r.status == "needs_parameter" and "holiday" in r.reason
    assert default_params("other")["holidays"] == []
    assert keys(run([xmas], P(holidays=["2025-12-25"]))["JT03"]) == ["x"]


# ---- JT04
@pytest.mark.parametrize("amt,hit", [("999.99", False), ("1000.00", True), ("1000.01", False), ("5000", True),
                                     ("2000.00", True), ("1500.00", False), ("0.00", False)])
def test_jt04_round_amounts(amt, hit):
    j = jr("a", date(2025, 6, 3), [("6100", amt), ("1000", "-" + amt)]) if amt != "0.00" else \
        jr("a", date(2025, 6, 3), [("6100", "0"), ("1000", "0")])
    assert (keys(run([j])["JT04"]) == ["a"]) is hit


def test_jt04_round_min_and_unit_are_parameters():
    j = jr("a", date(2025, 6, 3), [("6100", "500.00"), ("1000", "-500.00")])
    assert keys(run([j], P(round_unit="100", round_min="100"))["JT04"]) == ["a"]
    assert keys(run([j], P(round_unit="100", round_min="600"))["JT04"]) == []


# ---- JT05
def test_jt05_boundary_day_n_vs_n_plus_one():
    js = [simple(f"d{d}", date(2026, 3, d)) for d in (25, 26, 27, 31)]
    assert keys(run(js)["JT05"]) == ["d27", "d31"]  # N=5 covers 27..31
    assert keys(run(js, P(period_end_days=6))["JT05"]) == ["d26", "d27", "d31"]
    assert keys(run(js, P(period_end_days=0))["JT05"]) == []


# ---- JT06 / JT07
def test_jt06_entered_after_period_end():
    a = simple("a", date(2026, 3, 31), entry=date(2026, 4, 14))
    b = simple("b", date(2026, 3, 31), entry=date(2026, 3, 31))
    c = simple("c", date(2026, 3, 30), entry=date(2026, 4, 1))
    assert keys(run([a, b, c])["JT06"]) == ["c", "a"]


def test_jt07_boundary_30_vs_31_days():
    base = date(2025, 7, 1)
    a = simple("a", base, entry=base + timedelta(days=30))
    b = simple("b", base, entry=base + timedelta(days=31))
    r = run([a, b])["JT07"]
    assert keys(r) == ["b"] and r.exceptions[0].facts["days_after_posting"] == "31"
    assert keys(run([a, b], P(entry_lag_days=29))["JT07"]) == ["a", "b"]


def test_not_applicable_when_capability_missing():
    res = run([simple("a")], caps={"entry_date": "no", "users": "no", "document_date": "no", "manual_flag": "no",
                                   "voucher_flags": "no"})
    for tid in ("JT06", "JT07", "JT08", "JT09", "JT10", "JT11", "JT18"):
        assert res[tid].status == "not_applicable", tid
    assert "no user names" in res["JT09"].reason and res["JT01"].status == "run"


def test_partial_capability_tests_only_journals_with_the_field():
    a = simple("a", date(2025, 7, 1), entry=date(2025, 9, 1))
    b = simple("b", date(2025, 7, 1))  # no entry date
    r = run([a, b], caps={"entry_date": "partial"})["JT07"]
    assert r.population_count == 1 and keys(r) == ["a"] and "1 journals without an entry date not tested" in r.reason


# ---- JT08
def test_jt08_document_date_gap():
    a = simple("a", date(2025, 11, 12), doc=date(2025, 8, 1))
    b = simple("b", date(2025, 11, 12), doc=date(2025, 9, 13))  # exactly 60 days
    c = simple("c", date(2025, 11, 12), doc=date(2025, 9, 12))  # 61
    d = simple("d", date(2025, 11, 12), doc=date(2026, 2, 1))   # a document date after posting counts too
    assert keys(run([a, b, c, d])["JT08"]) == ["a", "c", "d"]


# ---- JT09
def users(names):
    return [simple(f"j{i}", date(2025, 6, 3) + timedelta(days=i % 20), amt=f"{10 + i}.11", by=n) for i, n in enumerate(names)]


def test_jt09_rare_user_by_share_and_count():
    js = users(["jsmith"] * 49 + ["tmorgan"])  # 1/50 = 2% is not below 2%
    assert keys(run(js)["JT09"]) == []
    js = users(["jsmith"] * 60 + ["tmorgan"] * 1)
    r = run(js)["JT09"]
    assert keys(r) == ["j60"] and r.exceptions[0].facts["user"] == "tmorgan" and r.exceptions[0].facts["reason"] == "rare user"
    js = users(["jsmith"] * 1000 + ["tmorgan"] * 11)  # share < 2% but more than 10 entries
    assert keys(run(js)["JT09"]) == []


def test_jt09_expected_users_blank_and_unicode_casefold():
    js = users(["jsmith"] * 5 + ["akhan"] * 5)
    assert keys(run(js, P(expected_users=["jsmith"]))["JT09"]) == [f"j{i}" for i in range(5, 10)]
    js = users(["Jsmith", " JSMITH ", "jsmith", "ÉLODIE", "élodie"] * 4)
    assert keys(run(js, P(expected_users=["jsmith", "Élodie"]))["JT09"]) == []
    js = users(["jsmith"] * 30 + [""])
    r = run(js)["JT09"]
    assert keys(r) == ["j30"] and r.exceptions[0].facts["user"] == "(blank)"


# ---- JT10 / JT11
def test_jt10_jt11_manual_to_revenue_and_cash():
    rev = jr("rev", date(2025, 6, 3), [("4000", "10.10"), ("1100", "-10.10")])
    cash = jr("cash", date(2025, 6, 3), [("1000", "10.10"), ("1100", "-10.10")])
    auto = jr("auto", date(2025, 6, 3), [("4000", "10.10"), ("1000", "-10.10")], manual=False)
    res = run([rev, cash, auto])
    assert keys(res["JT10"]) == ["rev"] and keys(res["JT11"]) == ["cash"]
    assert res["JT10"].population_count == 2  # the manual journals
    assert res["JT10"].exceptions[0].facts == {"revenue_accounts": "4000 Sales"}


def test_jt10_unknown_manual_flag_for_some_journals():
    js = [jr("a", date(2025, 6, 3), [("4000", "5"), ("1100", "-5")], manual=None), simple("b")]
    r = run(js, caps={"manual_flag": "partial"})["JT10"]
    assert r.population_count == 1 and keys(r) == []


def test_user_changed_class_changes_the_result():
    accts = dict(ACCTS)
    accts["6100"] = Account("6100", "Rent", "6100", "", "revenue", "user")
    j = jr("a", date(2025, 6, 3), [("6100", "5"), ("1000", "-5")])
    assert keys(run([j], accounts=accts)["JT10"]) == ["a"] and keys(run([j])["JT10"]) == []


# ---- JT12
def test_jt12_three_vs_four_lines():
    base = [jr(f"c{i}", date(2025, 6, 3) + timedelta(days=i), [("6100", f"{i + 1}.50"), ("1000", f"-{i + 1}.50")])
            for i in range(10)]
    odd3 = [jr(f"t{i}", date(2025, 7, 3) + timedelta(days=i), [("2900", f"{i + 1}.25"), ("1000", f"-{i + 1}.25")]) for i in range(3)]
    r = run(base + odd3)["JT12"]
    assert keys(r) == ["t0", "t1", "t2"] and "(3 lines)" in r.exceptions[0].facts["accounts"]
    odd4 = odd3 + [jr("t3", date(2025, 7, 9), [("2900", "9.25"), ("1000", "-9.25")])]
    assert keys(run(base + odd4)["JT12"]) == []
    assert "(1 line)" in run([jr("s", date(2025, 6, 3), [("2900", "1"), ("1000", "-1")])])["JT12"].exceptions[0].facts["accounts"]


# ---- JT13
def test_jt13_same_day_vs_dup_days_and_group_numbers():
    a = jr("a", date(2026, 1, 14), [("5000", "4210.50"), ("2100", "-4210.50")])
    b = jr("b", date(2026, 1, 14), [("5000", "4210.50"), ("2100", "-4210.50")])
    c = jr("c", date(2026, 1, 16), [("5000", "4210.50"), ("2100", "-4210.50")])
    r = run([a, b, c])["JT13"]
    assert keys(r) == ["a", "b"] and r.exceptions[0].facts == {"group": "1", "matched_on": "same value and lines", "others": "b"}
    assert keys(run([a, b, c], P(dup_days=2))["JT13"]) == ["a", "b", "c"]
    diff_lines = jr("d", date(2026, 1, 14), [("6300", "4210.50"), ("2100", "-4210.50")])
    assert keys(run([a, diff_lines])["JT13"]) == []


def test_jt13_document_reference_duplicates_and_groups():
    a = jr("a", date(2026, 1, 14), [("5000", "10.00"), ("2100", "-10.00")], base="purchase", ref="WS-4471")
    b = jr("b", date(2026, 2, 14), [("5000", "99.00"), ("2100", "-99.00")], base="purchase", ref="ws 4471")
    c = jr("c", date(2026, 2, 14), [("5000", "77.00"), ("2100", "-77.00")], base="sales", ref="WS-4471")
    e = jr("e", date(2026, 2, 15), [("5000", "55.00"), ("2100", "-55.00")], base="purchase", ref="")
    f = jr("f", date(2026, 2, 16), [("5000", "56.00"), ("2100", "-56.00")], base="purchase", ref="")
    r = run([a, b, c, e, f])["JT13"]
    assert keys(r) == ["a", "b"] and r.exceptions[0].facts["matched_on"] == "same document reference"


def test_jt13_both_criteria_make_one_group():
    mk = lambda k, d: jr(k, d, [("5000", "4210.50"), ("2100", "-4210.50")], base="purchase", ref="WS-4471")  # noqa: E731
    r = run([mk("a", date(2026, 1, 14)), mk("b", date(2026, 1, 14))])["JT13"]
    assert [e.facts["group"] for e in r.exceptions] == ["1", "1"]
    assert r.exceptions[0].facts["matched_on"] == "same document reference and same value and lines"


# ---- JT14
def test_jt14_short_descriptions():
    short = jr("s", date(2025, 6, 3), [("6100", "5"), ("1000", "-5")], narration="adj")
    ok = jr("ok", date(2025, 6, 3), [("6100", "6"), ("1000", "-6")], narration="Rent for June")
    mixed = jr("m", date(2025, 6, 3), [("6100", "7"), ("1000", "-7")], narration="adj")
    mixed.lines[0].description = "Rent for June"
    assert keys(run([short, ok, mixed])["JT14"]) == ["s"]
    assert keys(run([short], P(min_desc_len=3))["JT14"]) == []
    blank = jr("b", date(2025, 6, 3), [("6100", "5"), ("1000", "-5")], narration="")
    assert keys(run([blank])["JT14"]) == ["b"]


# ---- JT15
def test_jt15_suspense_by_class_and_by_name():
    a = jr("a", date(2025, 6, 3), [("2900", "5"), ("1100", "-5")])
    accts = {**ACCTS, "7000": Account("7000", "Bank clearing account", "7000", "", "asset"),
             "7001": Account("7001", "Ask My Accountant", "7001", "", "other")}
    b = jr("b", date(2025, 6, 3), [("7000", "5"), ("1100", "-5")])
    c = jr("c", date(2025, 6, 3), [("7001", "5"), ("1100", "-5")])
    d = simple("d")
    assert keys(run([a, b, c, d], accounts=accts)["JT15"]) == ["a", "b", "c"]
    assert keys(run([b], P(suspense_words=[]), accounts=accts)["JT15"]) == []


# ---- JT16
def seq(prefix, nums, jtype="SI", width=4, **kw):
    return [jr(f"{jtype}{prefix}{n}", date(2025, 6, 3), [("1100", f"{n}.10"), ("4000", f"-{n}.10")], number=f"{prefix}{str(n).zfill(width)}",
               jtype=jtype, manual=False, **kw) for n in nums]


def test_jt16_gap_range_repeat_sparse_and_min_group():
    r = run(seq("SI-", [1, 2, 3, 6, 7, 10]))["JT16"]
    assert [e.subject for e in r.exceptions] == ["SI-0004 to SI-0005 missing (2)", "SI-0008 to SI-0009 missing (2)"]
    assert all(e.journal_key is None and e.value == 0 for e in r.exceptions)
    r = run(seq("SI-", [1, 2, 4]))["JT16"]
    assert [e.subject for e in r.exceptions] == ["SI-0003 missing"]
    rep = seq("SI-", [1, 2, 3, 3])
    rep[3].key = "dup"
    r = run(rep)["JT16"]
    assert sorted(keys(r)) == sorted(["SISI-3", "dup"]) and r.exceptions[0].facts["used_times"] == "2"
    assert run(seq("SI-", [1, 5]))["JT16"].exception_count == 0  # under the minimum group size
    assert run(seq("SI-", [1, 2, 4000]))["JT16"].exceptions[0].subject == "numbering is sparse: 3997 missing"
    assert run(seq("SI-", [1, 2, 4000]))["JT16"].exception_count == 1


def test_jt16_series_are_separate_and_width_is_kept():
    js = seq("SI-", [1, 2, 4], width=3) + seq("PI-", [1, 2, 3], jtype="PI") + seq("INV", [8, 9, 11], jtype="INV", width=2)
    r = run(js)["JT16"]
    assert sorted(e.subject for e in r.exceptions) == ["INV10 missing", "SI-003 missing"]
    assert r.population_count == 9


def test_jt16_cancelled_vouchers_still_use_their_number():
    js = seq("SI-", [1, 2, 4])
    c = seq("SI-", [3], flags=("cancelled",))[0]
    assert run(js + [c])["JT16"].exception_count == 0


def test_jt16_text_numbers_are_ignored_and_exception_value_counts_repeats_once():
    js = [simple(f"x{i}", number="JV-AB") for i in range(5)]
    assert run(js)["JT16"].population_count == 0
    rep = seq("SI-", [1, 2, 3, 3])
    rep[3].key = "dup"
    r = run(rep)["JT16"]
    assert r.exception_value == sum(e.value for e in r.exceptions)


# ---- JT17 / JT18
def test_jt17_large_amounts_and_needs_parameter():
    big, edge, small = [simple(k, amt=a) for k, a in (("big", "50000.01"), ("edge", "50000.00"), ("small", "49999.99"))]
    assert keys(run([big, edge, small])["JT17"]) == ["big", "edge"]
    p = default_params("uk")
    r = run([big], p)["JT17"]
    assert r.status == "needs_parameter"


def test_jt18_flagged_vouchers_are_the_population():
    js = [simple("a", flags=("cancelled",)), simple("b", flags=("optional", "post_dated")), simple("c")]
    r = run(js)["JT18"]
    assert keys(r) == ["a", "b"] and r.population_count == 3 and r.exceptions[1].facts["flags"] == "optional, post_dated"


def test_flagged_vouchers_are_excluded_from_every_other_test():
    js = [simple("a", date(2025, 6, 14), flags=("cancelled",), amt="5000.00"), simple("b", date(2025, 6, 14), flags=("optional",))]
    res = run(js)
    for tid in ("JT01", "JT02", "JT04", "JT12", "JT17"):
        assert res[tid].population_count == 0 and res[tid].exception_count == 0, tid


# ---- ordering, determinism, edge cases
def test_exceptions_sorted_by_date_then_key_and_deterministic():
    js = [simple("z", date(2025, 6, 14)), simple("a", date(2025, 6, 21)), simple("m", date(2025, 6, 14))]
    r1 = run(js)["JT02"]
    r2 = run(list(reversed(js)))["JT02"]
    assert keys(r1) == ["m", "z", "a"] and keys(r2) == keys(r1)


def test_leap_day_and_period_boundaries_inclusive():
    leap = simple("leap", date(2028, 2, 29))  # a Tuesday
    d = ds([leap], start=date(2028, 1, 1), end=date(2028, 12, 31))
    res = {r.id: r for r in run_tests(d, {**default_params("uk"), "large_amount": "1"})}
    assert res["JT01"].population_count == 1 and res["JT02"].exception_count == 0
    first, last = simple("first", date(2025, 4, 1)), simple("last", date(2026, 3, 31))
    r = run([first, last])
    assert r["JT05"].exception_count == 1 and r["JT01"].population_count == 2


def test_zero_value_journal_is_never_round():
    z = jr("z", date(2025, 6, 3), [("6100", "0"), ("1000", "0")])
    assert keys(run([z])["JT04"]) == []


# ---- parameter validation
@pytest.mark.parametrize("bad", [{"nope": 1}, {"period_end_days": -1}, {"period_end_days": "x"}, {"period_end_days": 99999},
                                 {"period_end_days": True}, {"rare_user_share": 1.5}, {"rare_user_share": -0.1},
                                 {"large_amount": "-5"}, {"large_amount": "abc"}, {"weekend_days": [0]}, {"weekend_days": [8]},
                                 {"weekend_days": "6"}, {"holidays": ["2025-13-01"]}, {"holidays": "2025-01-01"},
                                 {"date_basis": "other"}, {"expected_users": "x"}, {"min_desc_len": 5000}])
def test_validate_params_rejects(bad):
    with pytest.raises(JournalFileError):
        validate_params(bad, default_params("uk"))


def test_validate_params_accepts_and_cleans():
    out = validate_params({"large_amount": "1,000.50", "weekend_days": [7, 6, 6], "holidays": ["2025-12-25", "2025-12-25"],
                           "rare_user_share": "0.05", "expected_users": [" a ", ""], "period_end_days": "7"},
                          default_params("uk"))
    assert out["large_amount"] == "1000.50" and out["weekend_days"] == [6, 7] and out["holidays"] == ["2025-12-25"]
    assert out["rare_user_share"] == 0.05 and out["expected_users"] == ["a"] and out["period_end_days"] == 7
    assert validate_params({"large_amount": ""}, {"large_amount": "5"})["large_amount"] is None


def test_presets():
    from ca_ai.journals.presets import all_presets, holidays_for, preset
    uk = preset("uk", date(2025, 12, 1), date(2026, 1, 31))
    assert uk["holidays"] == ["2025-12-25", "2025-12-26", "2026-01-01"] and uk["timezone"] == "Europe/London"
    assert preset("india", date(2025, 1, 1), date(2026, 12, 31))["holidays"][:3] == ["2025-01-26", "2025-08-15", "2025-10-02"]
    assert preset("india")["weekend_days"] == [7] and preset("other")["holidays"] == []
    assert set(all_presets()) == {"uk", "india", "other"}
    with pytest.raises(ValueError):
        preset("mars")
    assert len(holidays_for("uk")) == 24
