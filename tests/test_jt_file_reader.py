import io
from datetime import date, datetime
from decimal import Decimal

import pytest

from ca_ai.journals.model import JournalFileError
from ca_ai.journals.sources import ledger_file as lf
from ca_ai.tables import TableTooLarge, read_table_rows

PS, PE = date(2026, 1, 1), date(2026, 3, 31)
HEAD = "journal_id,line_no,posting_date,account_code,account_name,debit,credit,description,entered_by\n"


def load(gl, tb=None, *, name="gl.csv", jurisdiction="uk", tz="Europe/London", **kw):
    gl_b = gl.encode("utf-8") if isinstance(gl, str) else gl
    tb_b = tb.encode("utf-8") if isinstance(tb, str) else tb
    return lf.load_dataset_from_files(gl_b, name, tb_b, "tb.csv" if tb_b is not None else None, period_start=kw.pop("ps", PS),
                                      period_end=kw.pop("pe", PE), jurisdiction=jurisdiction, tz=tz, currency="GBP", **kw)


def csv(rows, head=HEAD):
    return head + "\n".join(rows) + "\n"


TWO = ["J1,1,2026-02-03,1000,Bank,100.00,,Rent,jsmith", "J1,2,2026-02-03,6100,Rent,,100.00,Rent,jsmith"]


@pytest.mark.parametrize("header,role", [
    ("JE_NUMBER", "journal_id"), ("Journal ID", "journal_id"), ("Voucher No", "journal_id"), ("Transaction ID", "journal_id"),
    ("JE_LINE_NUMBER", "line_no"), ("EFFECTIVE_DATE", "posting_date"), ("GL Date", "posting_date"),
    ("ENTRY_DATE", "entry_date"), ("Created On", "entry_date"), ("Invoice Date", "document_date"),
    ("Voucher Type", "journal_type"), ("SOURCE", "source"), ("GL_ACCOUNT_NUMBER", "account_code"),
    ("Nominal Code", "account_code"), ("Ledger Name", "account_name"), ("Account Type", "account_class"),
    ("Debit Amount", "debit"), ("Cr", "credit"), ("AMOUNT_CREDIT_DEBIT_INDICATOR", "indicator"),
    ("JE_LINE_DESCRIPTION", "description"), ("JE_HEADER_DESCRIPTION", "journal_description"), ("Posted By", "entered_by"),
    ("LAST_MODIFIED_BY", "modified_by"), ("Last Modified Date", "modified_at"), ("Narration", "description"),
])
def test_role_synonyms(header, role):
    assert role in lf.match_roles([header], lf.GL_ROLES)


def test_ads_style_file_with_amount_and_indicator():
    gl = ("JE_NUMBER,JE_LINE_NUMBER,EFFECTIVE_DATE,ENTRY_DATE,GL_ACCOUNT_NUMBER,AMOUNT,AMOUNT_CREDIT_DEBIT_INDICATOR,"
          "JE_LINE_DESCRIPTION,ENTERED_BY,SOURCE\n"
          "A1,1,2026-01-05,2026-01-06,1000,50.00,D,Cash in,u1,Manual\n"
          "A1,2,2026-01-05,2026-01-06,4000,50.00,C,Sale,u1,Manual\n")
    ds = load(gl)
    j = ds.journals[0]
    assert (j.lines[0].debit, j.lines[1].credit) == (Decimal("50.00"), Decimal("50.00"))
    assert j.entry_date == date(2026, 1, 6) and j.manual is True and j.entered_by == "u1"
    assert ds.capabilities["entry_date"] == "yes" and ds.capabilities["users"] == "yes"


def test_signed_amount_without_indicator_notes_it():
    gl = "journal_id,posting_date,account_name,amount\nA,2026-01-05,Bank,10.00\nA,2026-01-05,Sales,-10.00\n"
    ds = load(gl)
    assert ds.journals[0].lines[0].debit == 10 and ds.journals[0].lines[1].credit == 10
    assert any("positive = debit" in p for p in ds.load_problems)


def test_negative_debit_becomes_credit_with_problem():
    ds = load(csv(["J1,1,2026-02-03,1000,Bank,-100.00,,x,u", "J1,2,2026-02-03,6100,Rent,100.00,,x,u"]))
    assert ds.journals[0].lines[0].credit == 100 and ds.journals[0].lines[0].debit == 0
    assert any("negative debit" in p for p in ds.load_problems)


@pytest.mark.parametrize("text,expected", [("£1,234.50", "1234.50"), ("$5", "5.00"), ("€7.25", "7.25"), ("₹ 10", "10.00"),
                                           ("(1,234.50)", "-1234.50")])
def test_currency_symbols_in_amounts(text, expected):
    ds = load(csv([f'J1,1,2026-02-03,1000,Bank,"{text}",,x,u', "J1,2,2026-02-03,6100,Rent,,1.00,x,u"]))
    ln = ds.journals[0].lines[0]
    assert (ln.debit if ln.debit else -ln.credit) == Decimal(expected)


def test_more_than_two_decimals_rounds_half_up_with_problem():
    ds = load(csv(["J1,1,2026-02-03,1000,Bank,10.005,,x,u", "J1,2,2026-02-03,6100,Rent,,10.01,x,u"]))
    assert ds.journals[0].lines[0].debit == Decimal("10.01")
    assert any("more than 2 decimals" in p for p in ds.load_problems)


def test_european_amount_is_rejected_not_misread():
    ds = load(csv(['J1,1,2026-02-03,1000,Bank,"1.234,56",,x,u', "J1,2,2026-02-03,6100,Rent,,1.00,x,u"]))
    assert ds.rejected_total == 1 and "European" in ds.rejected_rows[0]


@pytest.mark.parametrize("dates,order,assumed", [
    (["31/03/2026", "01/02/2026"], "dmy", False),
    (["03/31/2026", "01/02/2026"], "mdy", False),
    (["01/02/2026", "03/04/2026"], "dmy", True),
    (["2026-01-31", "2026-02-01"], "iso", False),
])
def test_date_order_detection(dates, order, assumed):
    out, used, was_assumed = lf.parse_date_column(dates, "d", __import__("zoneinfo").ZoneInfo("UTC"), None, "dmy")
    assert (used, was_assumed) == (order, assumed)
    assert all(isinstance(x, date) for x in out)


def test_ambiguous_date_follows_jurisdiction_default_and_says_so():
    z = __import__("zoneinfo").ZoneInfo("UTC")
    assert lf.parse_date_column(["01/02/2026"], "d", z, None, "dmy")[0][0] == date(2026, 2, 1)
    assert lf.parse_date_column(["01/02/2026"], "d", z, None, "mdy")[0][0] == date(2026, 1, 2)
    assert lf.parse_date_column(["01/02/2026"], "d", z, "mdy", "dmy")[0][0] == date(2026, 1, 2)
    ds = load(csv(["J1,1,01/02/2026,1000,Bank,5,,x,u", "J1,2,01/02/2026,6100,Rent,,5,x,u"]))
    assert ds.journals[0].posting_date == date(2026, 2, 1)
    assert any("date order assumed dd/mm/yyyy" in p for p in ds.load_problems)


def test_mixed_date_orders_fail():
    with pytest.raises(JournalFileError, match="mixed date orders"):
        load(csv(["J1,1,31/01/2026,1000,Bank,5,,x,u", "J1,2,01/31/2026,6100,Rent,,5,x,u"]))


def test_other_date_formats():
    z = __import__("zoneinfo").ZoneInfo("Europe/London")
    got, *_ = lf.parse_date_column(["31-Mar-2026", "5 Jan 2026", "2026/02/03", "29/02/2028", "1.2.26", "31/3/26"], "d", z, None, "dmy")
    assert got[:3] == [date(2026, 3, 31), date(2026, 1, 5), date(2026, 2, 3)]
    assert got[3] == date(2028, 2, 29) and got[4] == date(2026, 2, 1) and got[5] == date(2026, 3, 31)
    bad = lf.parse_date_column(["30/02/2026", "45000", "garbage"], "d", z, None, "dmy")[0]
    assert all(isinstance(x, str) for x in bad)
    assert "serial" in bad[1]


def test_timezone_conversion_for_dates_with_offsets():
    z = __import__("zoneinfo").ZoneInfo("Europe/London")
    got = lf.parse_date_column(["2026-03-31T23:30:00-07:00", "2026-03-31T23:30:00Z", "2026-03-31 23:30:00"], "d", z, None, "dmy")[0]
    assert got == [date(2026, 4, 1), date(2026, 4, 1), date(2026, 3, 31)]  # London is on BST: 00:30 on 1 April


def test_excel_date_cells_are_used_as_is():
    import openpyxl
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.append(["journal_id", "posting_date", "account_name", "debit", "credit"])
    ws.append(["X1", datetime(2026, 2, 3), "Bank", 5, None])
    ws.append(["X1", datetime(2026, 2, 3), "Sales", None, 5])
    buf = io.BytesIO()
    wb.save(buf)
    ds = load(buf.getvalue(), name="gl.xlsx")
    assert ds.journals[0].posting_date == date(2026, 2, 3) and ds.journals[0].value == 5


def test_banner_rows_are_skipped_and_row_numbers_stay_true():
    gl = "# SYNTHETIC SAMPLE DATA\n# second banner\n" + csv(["J1,1,2026-02-03,1000,Bank,5,,x,u", ",2,2026-02-03,6100,Rent,,5,x,u"])
    ds = load(gl)
    assert ds.rejected_rows == ["row 5: no journal id"]  # banner 2 lines + header = line 3, first data line is 4, second 5


def test_header_only_file_gives_zero_journals():
    ds = load(HEAD)
    assert ds.journals == [] and ds.rejected_total == 0


@pytest.mark.parametrize("data", [b"", b"   \n\n", "# only a banner\n"])
def test_empty_file_refused(data):
    with pytest.raises(JournalFileError):
        load(data)


def test_bank_statement_is_refused():
    stmt = ("Date,Narration,Chq./Ref.No.,Withdrawal Amt.,Deposit Amt.,Closing Balance\n"
            "01/10/2026,OPENING BALANCE,,,,\"2,00,000.00\"\n")
    with pytest.raises(JournalFileError, match="bank statement"):
        load(stmt)


def test_ledger_list_is_refused():
    with pytest.raises(JournalFileError):
        load("Ledger Name,Group\nCash,Cash-in-Hand\nSales,Sales Accounts\n")


def test_tb_as_gl_is_refused_with_missing_columns():
    with pytest.raises(JournalFileError, match="general-ledger"):
        load("account_code,account_name,opening_balance,closing_balance,account_class\n1000,Bank,0,5,cash\n")


@pytest.mark.parametrize("name", ["a.xls", "a.pdf", "a.docx", "a"])
def test_wrong_extensions_refused(name):
    with pytest.raises(JournalFileError):
        load(b"data", name=name)


def test_binary_file_named_csv_is_refused_clearly():
    with pytest.raises(JournalFileError, match="binary|text file"):
        load(b"\x00\x01\x02" * 100 + b"PK", name="gl.csv")


def test_fake_xlsx_is_refused_clearly():
    with pytest.raises(JournalFileError, match="Excel"):
        load(b"%PDF-1.4 not really", name="gl.xlsx")


def test_missing_journal_id_is_rejected_listed_and_forces_not_complete():
    from ca_ai.journals.completeness import check_completeness
    gl = csv(TWO + [",3,2026-02-03,6100,Rent,5,,x,u"])
    ds = load(gl, "account_code,account_name,opening_balance,closing_balance\n1000,Bank,0,100\n6100,Rent,0,-100\n")
    assert ds.rejected_total == 1 and "no journal id" in ds.rejected_rows[0]
    c = check_completeness(ds)
    assert c.status == "not_complete" and any("couldn't be read" in r for r in c.reasons)


@pytest.mark.parametrize("row,why", [
    ("J1,1,,1000,Bank,5,,x,u", "no posting date"), ("J1,1,2026-02-03,,,5,,x,u", "no account"),
    ("J1,1,2026-02-03,1000,Bank,,,x,u", "no debit or credit"), ("J1,1,not a date,1000,Bank,5,,x,u", "isn't a date"),
    ("J1,1,2026-02-03,1000,Bank,abc,,x,u", "not an amount")])
def test_each_kind_of_rejected_row(row, why):
    ds = load(csv([row]))
    assert ds.rejected_total == 1 and why in ds.rejected_rows[0]


def test_rejected_rows_are_capped_when_listed_but_all_counted():
    rows = [f",{i},2026-02-03,1000,Bank,5,,x,u" for i in range(250)]
    ds = load(csv(rows))
    assert ds.rejected_total == 250 and len(ds.rejected_rows) == 200


def test_one_journal_on_two_dates_uses_earliest_and_says_so():
    ds = load(csv(["J1,1,2026-02-03,1000,Bank,5,,x,u", "J1,2,2026-02-05,6100,Rent,,5,x,u"]))
    assert ds.journals[0].posting_date == date(2026, 2, 3)
    assert any("lines on 2 dates" in p for p in ds.load_problems)


def test_outside_period_journals_are_excluded_and_counted():
    ds = load(csv(TWO + ["J2,1,2025-12-31,1000,Bank,5,,x,u", "J2,2,2025-12-31,6100,Rent,,5,x,u",
                         "J3,1,2026-04-01,1000,Bank,5,,x,u", "J3,2,2026-04-01,6100,Rent,,5,x,u",
                         "J4,1,2026-03-31,1000,Bank,5,,x,u", "J4,2,2026-01-01,6100,Rent,,5,x,u"]))
    assert ds.outside_period == 2 and {j.number for j in ds.journals} == {"J1", "J4"}  # boundaries are inclusive


@pytest.mark.parametrize("encoding,sep", [("utf-8-sig", ","), ("cp1252", ","), ("utf-8", ";"), ("utf-8", "\t")])
def test_encodings_and_delimiters(encoding, sep):
    text = (HEAD + "J1,1,2026-02-03,1000,Café Bank,5.00,,Müller,jsmith\nJ1,2,2026-02-03,6100,Rent,,5.00,x,jsmith\n").replace(",", sep)
    ds = load(text.encode(encoding))
    assert len(ds.journals) == 1 and ds.journals[0].value == 5


def test_row_limit_gives_413(monkeypatch):
    monkeypatch.setattr(lf, "MAX_FILE_ROWS", 5)
    with pytest.raises(JournalFileError) as e:
        load(csv([f"J{i},1,2026-02-03,1000,Bank,5,,x,u" for i in range(10)]))
    assert e.value.status == 413 and "split the file by period" in str(e.value)
    with pytest.raises(TableTooLarge):
        read_table_rows(b"a,b\n1,2\n3,4\n5,6\n", "x.csv", 2)


def test_size_limit_gives_413(monkeypatch):
    monkeypatch.setattr(lf, "MAX_FILE_BYTES", 100)
    with pytest.raises(JournalFileError) as e:
        load("x" * 101)
    assert e.value.status == 413


def test_manual_flag_from_source_then_type_and_unknown():
    gl = ("journal_id,posting_date,account_code,debit,credit,journal_type,source\n"
          "A,2026-02-03,1,5,,SI,sales\nA,2026-02-03,2,,5,SI,sales\nB,2026-02-03,1,5,,JNL,\nB,2026-02-03,2,,5,JNL,\n"
          "C,2026-02-03,1,5,,,Manual\nC,2026-02-03,2,,5,,Manual\n")
    ds = load(gl)
    by = {j.number: j for j in ds.journals}
    assert (by["A"].manual, by["B"].manual, by["C"].manual) == (False, True, True)
    assert by["A"].base_type == "sales" and by["B"].base_type == "journal"
    assert load(csv(TWO)).journals[0].manual is None  # no source or type column


def test_users_blank_and_missing_capabilities():
    ds = load(csv(["J1,1,2026-02-03,1000,Bank,5,,x,", "J1,2,2026-02-03,6100,Rent,,5,x,"]))
    assert ds.capabilities["users"] == "no" and ds.journals[0].entered_by == ""
    ds = load("journal_id,posting_date,account_code,debit,credit\nJ1,2026-02-03,1,5,\nJ1,2026-02-03,2,,5\n")
    assert ds.journals[0].entered_by is None and ds.capabilities["entry_date"] == "no"


def test_control_characters_are_stripped():
    ds = load(csv(["J1,1,2026-02-03,1000,Bank,5,,bad\x00text\x07,u", "J1,2,2026-02-03,6100,Rent,,5,x,u"]))
    assert ds.journals[0].narration == "badtext"


def test_tb_matching_by_code_by_name_and_extras():
    gl = csv(TWO)
    tb = "account_code,account_name,opening_balance,closing_balance\n1000,Bank,0,100\n6100,Rent,0,-100\n9999,Old,0,0\n"
    ds = load(gl, tb)
    assert {t.account for t in ds.trial_balance} == {"1000", "6100", "9999"}
    gl_names = "journal_id,posting_date,account_name,debit,credit\nJ1,2026-02-03,Bank,5,\nJ1,2026-02-03,rent  ,,5\n"
    tb2 = "account_name,closing_balance,opening_balance\nBANK,5,0\nRent,-5,0\n"
    ds2 = load(gl_names, tb2)
    assert {t.account for t in ds2.trial_balance} == {"Bank", "rent"} and len(ds2.accounts) == 2


def test_tb_debit_credit_columns_and_missing_openings():
    gl = csv(TWO)
    tb = "account_code,account_name,closing_debit,closing_credit\n1000,Bank,100,\n6100,Rent,,100\nTotal,,100,100\n"
    ds = load(gl, tb)
    assert [t.closing for t in ds.trial_balance] == [Decimal("100.00"), Decimal("-100.00")]
    assert all(t.opening is None for t in ds.trial_balance)
    with pytest.raises(JournalFileError, match="closing"):
        load(gl, "account_code,account_name,opening_balance\n1000,Bank,0\n")


def test_classes_from_file_else_guessed_and_marked():
    gl = ("journal_id,posting_date,account_name,account_type,debit,credit\n"
          "J1,2026-02-03,Bank,Bank,5,\nJ1,2026-02-03,Trade Creditors,,,5\n")
    ds = load(gl)
    assert ds.accounts["Bank"].cls == "cash" and ds.accounts["Bank"].cls_source == "source"
    assert ds.accounts["Trade Creditors"].cls == "payable" and ds.accounts["Trade Creditors"].cls_source == "guessed"
    assert any("guessed" in p for p in ds.load_problems)


@pytest.mark.parametrize("name,cls", [("Petty cash", "cash"), ("Suspense account", "suspense"), ("Sales", "revenue"),
                                      ("VAT Control", "tax"), ("Trade Debtors", "receivable"), ("Wages and Salaries", "expense"),
                                      ("Share Capital", "equity"), ("Widgets", "other"), ("Clearing - bank", "suspense")])
def test_guess_class(name, cls):
    assert lf.guess_class(name) == cls


def test_preview_reports_mapping_and_sample():
    p = lf.preview_gl((HEAD + "\n".join(TWO) + "\n").encode(), "gl.csv", None, "uk", "Europe/London")
    assert p["columns"]["journal_id"] == "journal_id" and p["columns"]["debit"] == "debit"
    assert p["sample_rows"][0][0] == "J1" and p["problems"] == [] and p["date_order"] == "iso"
    amb = lf.preview_gl((HEAD + "J1,1,01/02/2026,1000,Bank,5,,x,u\n").encode(), "gl.csv", None, "uk", "Europe/London")
    assert amb["date_order_assumed"] is True and amb["date_order"] == "dmy"


def test_column_map_override():
    gl = "ID,When,Acct,Dr,Cr\nJ1,2026-02-03,Bank,5,\nJ1,2026-02-03,Rent,,5\n"
    with pytest.raises(JournalFileError):
        load(gl)
    ds = load(gl, column_map={"journal_id": "ID", "posting_date": "When", "account_name": "Acct", "debit": "Dr", "credit": "Cr"})
    assert ds.journals[0].value == 5
    with pytest.raises(JournalFileError, match="no column headed"):
        load(gl, column_map={"journal_id": "Nope"})
    with pytest.raises(JournalFileError, match="unknown column role"):
        load(gl, column_map={"bogus": "ID"})


def test_file_hashes_are_recorded():
    import hashlib
    gl = csv(TWO).encode()
    ds = load(gl)
    assert ds.files[0]["sha256"] == hashlib.sha256(gl).hexdigest()
