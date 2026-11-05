from datetime import date
from decimal import Decimal

import pytest

from ca_ai.ledgers import read_ledgers
from ca_ai.statements import StatementError, parse_date, read_statement

from conftest import STATEMENT_CSV

WRAPPED = """Date,Narration,Chq./Ref.No.,Withdrawal Amt.,Deposit Amt.,Closing Balance
01/10/2026,OPENING BALANCE,,,,"2,00,000.00"
01/10/2026,UPI-STATE POWER-ELEC BILL,,"4,320.00",,"1,95,680.00"
02/10/2026,NEFT CR-RAVI TEXTILES-INV 0457,N2210,,"52,500.00","2,48,180.00"
,  PART PAYMENT,,,,
31/10/2026,CHGS-SMS ALERT CHARGES QTR SEP26,,17.70,,"2,48,162.30"
"""


def test_reads_an_hdfc_style_export():
    result = read_statement(STATEMENT_CSV.encode(), "statement.csv")
    assert result.problems == []
    assert [ln.narration for ln in result.lines][0] == "UPI-STATE POWER-ELEC BILL"
    first, second = result.lines[0], result.lines[1]
    assert (first.line_no, first.date, first.debit, first.credit) == (1, date(2026, 10, 1), Decimal("4320.00"), 0)
    assert second.reference == "N123" and second.drcr == "Dr" and second.amount == Decimal("42000.00")


def test_wrapped_narration_is_joined_and_credits_are_read():
    result = read_statement(WRAPPED.encode(), "s.csv")
    assert result.problems == []
    line = result.lines[1]
    assert line.narration == "NEFT CR-RAVI TEXTILES-INV 0457 PART PAYMENT"
    assert line.drcr == "Cr" and line.credit == Decimal("52500.00")


def test_a_broken_running_balance_is_reported():
    broken = WRAPPED.replace('"2,48,180.00"', '"2,48,100.00"')
    problems = read_statement(broken.encode(), "s.csv").problems
    assert problems and "balance doesn't follow" in problems[0]


def test_newest_first_statements_are_put_in_date_order():
    rows = WRAPPED.splitlines()
    header, body = rows[0], [r for r in rows[1:] if r and not r.startswith((",", "01/10/2026,OPENING"))]
    result = read_statement("\n".join([header, *reversed(body)]).encode(), "s.csv")
    assert result.newest_first and result.problems == []
    assert [ln.date.day for ln in result.lines] == [1, 2, 31]


def test_single_amount_column_with_dr_cr():
    text = ('Txn Date,Description,Amount,Dr/Cr,Balance\n'
            '03-Oct-2026,ATM WDL-ANDHERI W,"10,000.00",DR,"90,000.00"\n'
            '04-Oct-2026,INT CR-SB INTEREST Q2,"1,245.00",CR,"91,245.00"\n')
    result = read_statement(text.encode(), "s.csv")
    assert result.problems == []
    assert [(ln.drcr, ln.amount) for ln in result.lines] == [("Dr", Decimal("10000.00")), ("Cr", Decimal("1245.00"))]


def test_golden_set_format_keeps_the_correct_ledger():
    text = ("date,narration,debit,credit,correct_ledger,notes\n"
            "2026-10-03,UPI-STATE POWER-ELEC BILL,4320.00,,Electricity Charges,\n"
            "2026-10-07,UPI/629912345678/PAYTM QR,850.00,,ASK CA,narration doesn't say\n")
    lines = read_statement(text.encode(), "bank_lines.csv").lines
    assert [ln.expected_ledger for ln in lines] == ["Electricity Charges", "ASK CA"]


def test_excel_files_are_read():
    openpyxl = pytest.importorskip("openpyxl")
    import io
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.append(["Txn Date", "Narration", "Debit", "Credit", "Balance"])
    ws.append([date(2026, 10, 1), "UPI-STATE POWER-ELEC BILL", 4320, None, 95680])
    buf = io.BytesIO()
    wb.save(buf)
    lines = read_statement(buf.getvalue(), "statement.xlsx").lines
    assert lines[0].date == date(2026, 10, 1) and lines[0].debit == Decimal("4320.00")


def test_unreadable_files_get_a_clear_message():
    with pytest.raises(StatementError, match="PDF"):
        read_statement(b"%PDF-1.7", "statement.pdf")
    with pytest.raises(StatementError, match="header row"):
        read_statement(b"just,some,text\n1,2,3\n", "s.csv")


@pytest.mark.parametrize("text, expected", [
    ("03/10/2026", date(2026, 10, 3)), ("03-10-26", date(2026, 10, 3)), ("03-Oct-2026", date(2026, 10, 3)),
    ("03 Oct 2026", date(2026, 10, 3)), ("2026-10-03", date(2026, 10, 3)), ("03/10/2026 10:15:00", date(2026, 10, 3)),
    ("Opening Balance", None), ("", None),
])
def test_parse_date(text, expected):
    assert parse_date(text) == expected


def test_read_ledgers_with_groups_and_without_header():
    with_groups = read_ledgers(b"ledger,group\nHDFC Bank,Bank Accounts\nCash,Cash-in-Hand\nhdfc bank,Bank Accounts\n", "l.csv")
    assert [(led.name, led.is_cash_or_bank) for led in with_groups] == [("HDFC Bank", True), ("Cash", True)]
    names_only = read_ledgers(b"Electricity Charges\nRent\n", "l.csv")
    assert [led.name for led in names_only] == ["Electricity Charges", "Rent"]
