import xml.etree.ElementTree as ET
from datetime import date
from decimal import Decimal

import pytest

from ca_ai.checks import run_checks
from ca_ai.config import EgressBlocked
from ca_ai.money import to_money
from ca_ai.statements import StatementLine
from ca_ai.store import BatchLine
from ca_ai.tally import TallyClient, TallyError, parse_import_response, parse_ledgers, vouchers_xml
from ca_ai.vouchers import Entry, voucher_for_line

from conftest import LEDGERS, LEDGER_EXPORT


def line(narration, debit="0", credit="0", n=1, day=1):
    return StatementLine(n, date(2026, 10, day), narration, to_money(debit), to_money(credit))


def test_payment_receipt_and_contra():
    pay = voucher_for_line(line("UPI-STATE POWER-ELEC BILL", debit="4320"), "Electricity Charges", "HDFC Bank", False)
    assert pay.vtype == "Payment" and pay.is_balanced()
    assert pay.entries == [Entry("Electricity Charges", Decimal("4320.00")), Entry("HDFC Bank", Decimal("-4320.00"))]
    rec = voucher_for_line(line("NEFT CR-RAVI TEXTILES", credit="52500"), "Ravi Textiles (Sundry Debtors)", "HDFC Bank", False)
    assert rec.vtype == "Receipt" and rec.entries[0] == Entry("HDFC Bank", Decimal("52500.00"))
    contra = voucher_for_line(line("ATM WDL-ANDHERI W", debit="10000"), "Cash", "HDFC Bank", True)
    assert contra.vtype == "Contra" and contra.total == Decimal("10000.00")


def test_voucher_xml_uses_tallys_sign_convention():
    v = voucher_for_line(line("UPI-STATE POWER-ELEC BILL", debit="4320"), "Electricity Charges", "HDFC Bank", False)
    root = ET.fromstring(vouchers_xml("Example Traders (Shadow)", [v]))
    assert root.findtext("BODY/IMPORTDATA/REQUESTDESC/STATICVARIABLES/SVCURRENTCOMPANY") == "Example Traders (Shadow)"
    voucher = root.find(".//VOUCHER")
    assert voucher.get("VCHTYPE") == "Payment" and voucher.findtext("DATE") == "20261001"
    dr, cr = voucher.findall("ALLLEDGERENTRIES.LIST")
    assert (dr.findtext("LEDGERNAME"), dr.findtext("ISDEEMEDPOSITIVE"), dr.findtext("AMOUNT")) == ("Electricity Charges", "Yes", "-4320.00")
    assert (cr.findtext("LEDGERNAME"), cr.findtext("ISDEEMEDPOSITIVE"), cr.findtext("AMOUNT")) == ("HDFC Bank", "No", "4320.00")


def test_voucher_xml_escapes_special_characters():
    v = voucher_for_line(line("PAY <SHAH & SONS>", debit="100"), "Shah & Sons <Pvt>", "HDFC Bank", False)
    root = ET.fromstring(vouchers_xml("A & B Traders", [v]))
    assert root.find(".//LEDGERNAME").text == "Shah & Sons <Pvt>"


def test_import_responses():
    ok = parse_import_response("<RESPONSE><CREATED>3</CREATED><ALTERED>0</ALTERED><ERRORS>0</ERRORS></RESPONSE>")
    assert ok.ok and ok.created == 3
    bad = parse_import_response("<RESPONSE><CREATED>0</CREATED><ERRORS>1</ERRORS>"
                                "<LINEERROR>Ledger &apos;X&apos; does not exist!</LINEERROR></RESPONSE>")
    assert not bad.ok and bad.line_errors == ["Ledger 'X' does not exist!"]
    with pytest.raises(TallyError):
        parse_import_response("<html>not tally</html>")


def test_ledger_export_with_control_characters():
    ledgers = parse_ledgers(LEDGER_EXPORT)
    assert [(led.name, led.group) for led in ledgers] == [
        ("HDFC Bank", "Bank Accounts"), ("Shah & Sons", "Sundry Creditors"), ("Cash", "Cash-in-Hand")]


def test_the_client_refuses_anything_off_this_pc():
    with pytest.raises(EgressBlocked):
        TallyClient("http://192.168.1.10:9000")
    with pytest.raises(EgressBlocked):
        TallyClient("http://example.com:9000")


def test_client_against_a_fake_tally(fake_tally):
    client = TallyClient(fake_tally.url)
    assert client.is_running()
    v = voucher_for_line(line("UPI-STATE POWER-ELEC BILL", debit="4320"), "Electricity Charges", "HDFC Bank", False)
    outcome = client.import_vouchers("Example Traders (Shadow)", [v])
    assert outcome.ok and outcome.created == 1
    assert "Example Traders (Shadow)" in fake_tally.requests[-1]
    assert [led.name for led in client.fetch_ledgers("Example Traders")] == ["HDFC Bank", "Shah & Sons", "Cash"]


def test_unreachable_tally_gives_a_clear_message():
    with pytest.raises(TallyError, match="can't reach TallyPrime"):
        TallyClient("http://127.0.0.1:9", timeout=2).fetch_ledgers("X")


def batch_line(n, ledger, *, source="model", needs_review=True, reviewed_by=None, day=1, debit="100"):
    return BatchLine(1, n, date(2026, 10, day), f"LINE {n}", to_money(debit), Decimal("0.00"), None, "",
                     ledger, ledger, source, needs_review, "", reviewed_by, None)


def test_checks_find_every_kind_of_problem():
    lines = [
        batch_line(1, None),
        batch_line(2, "Not A Ledger", reviewed_by="CA"),
        batch_line(3, "Electricity Charges", day=15),
        batch_line(4, "HDFC Bank", reviewed_by="CA"),
        batch_line(5, "Cash", source="rule", needs_review=False, day=31),
    ]
    checks = run_checks(lines, LEDGERS, "HDFC Bank", ["row 9: the balance doesn't follow"], educational_mode=True)
    found = {(c.code, c.line_no, c.severity) for c in checks}
    assert ("import", None, "error") in found
    assert ("unmapped", 1, "error") in found
    assert ("unknown_ledger", 2, "error") in found
    assert ("not_reviewed", 3, "review") in found
    assert ("educational_date", 3, "warning") in found
    assert ("same_as_bank", 4, "error") in found
    assert not any(c.line_no == 5 for c in checks)  # a rule mapping on an allowed date is fine
