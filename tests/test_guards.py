"""Guards against changing what's already in the books (found 2026-11-14 with Tally's sample files)."""
from datetime import date
from decimal import Decimal

from ca_ai.bench.model_agent import EntryArgs, LedgerArgs, ModelImportReport, TallyTools, VoucherArgs
from ca_ai.guards import ledger_conflict, voucher_clash
from ca_ai.sheet_import import ImportReport, LedgerRec, SheetImportAgent, VoucherRec
from ca_ai.tally import ImportOutcome


class FakeLab:
    """Just enough of TallyLab: holds ledgers and vouchers, accepts every import, records what was posted."""

    books_from = "20230401"

    def __init__(self, ledgers=None, vouchers=None, leftovers=()):
        self.ledgers = dict(ledgers or {})  # casefolded name -> {"name", "group", "opening"}
        self.vouchers_ = list(vouchers or [])  # {"vtype", "number", "date"}
        self.harness_leftovers = set(leftovers)
        self.posted = []

    def ledger_brief(self):
        return {k: dict(v) for k, v in self.ledgers.items()}

    def ledger_groups(self):
        return {k: v["group"] for k, v in self.ledgers.items()}

    def ledger_names(self):
        return [v["name"] for v in self.ledgers.values()]

    def voucher_keys(self):
        return {(v["vtype"].casefold(), v["number"].casefold()): v["date"] for v in self.vouchers_}

    def import_xml(self, report, body):
        self.posted.append((report, body))
        return ImportOutcome(created=1), "<RESPONSE><CREATED>1</CREATED></RESPONSE>"


NATIONAL = {"national traders": {"name": "National Traders", "group": "Sundry Creditors", "opening": "15000.00 Cr"}}


def test_ledger_conflict_rules():
    have = NATIONAL["national traders"]
    assert "Sundry Creditors" in ledger_conflict(have, "Sundry Debtors", None)
    assert "opening balance" in ledger_conflict(have, "Sundry Creditors", (Decimal("15200"), "Dr"))
    assert ledger_conflict(have, "sundry creditors", (Decimal("15000"), "Cr")) is None  # same: adding details is fine
    assert ledger_conflict(have, "Sundry Creditors", None) is None
    assert ledger_conflict(None, "Sundry Debtors", None) is None


def test_voucher_clash_rules():
    keys = {("payment", "101"): "2024-02-01"}
    assert "already in the company" in voucher_clash(keys, "Payment", "101")
    assert voucher_clash(keys, "Receipt", "101") is None  # numbers are per voucher type
    assert voucher_clash(keys, "Payment", "") is None  # no number: nothing to clash with


def test_v1_leaves_a_conflicting_ledger_alone():
    lab = FakeLab(NATIONAL)
    report = ImportReport(file="x")
    led = LedgerRec(name="National Traders", group="Sundry Debtors", opening=(Decimal("15200"), "Dr"))
    SheetImportAgent()._create_ledger(lab, report, led, lab.ledger_brief())
    assert lab.posted == [] and len(report.flags) == 1 and "left as it is" in report.flags[0]


def test_v1_may_update_a_harness_leftover():
    lab = FakeLab(NATIONAL, leftovers={"national traders"})
    report = ImportReport(file="x")
    led = LedgerRec(name="National Traders", group="Sundry Debtors")
    SheetImportAgent()._create_ledger(lab, report, led, lab.ledger_brief())
    assert len(lab.posted) == 1 and report.flags == []


def test_v1_holds_a_repeated_voucher_number():
    ledgers = {n.casefold(): {"name": n, "group": g, "opening": ""} for n, g in
               (("Cash", "Cash-in-Hand"), ("Petrol", "Indirect Expenses"))}
    lab = FakeLab(ledgers, [{"vtype": "Payment", "number": "101", "date": "2024-02-01"}])
    report = ImportReport(file="x")
    v = VoucherRec(date(2023, 4, 1), "Payment", "101", [
        {"ledger": "Cash", "amount": Decimal("1000.00"), "drcr": "Cr"},
        {"ledger": "Petrol", "amount": Decimal("1000.00"), "drcr": "Dr"}])
    SheetImportAgent()._post_vouchers(lab, report, [v])
    assert lab.posted == [] and report.vouchers_created == []
    assert len(report.flags) == 1 and "not posted or renumbered" in report.flags[0]


def test_model_tools_refuse_both_and_say_so():
    lab = FakeLab({**NATIONAL, "cash": {"name": "Cash", "group": "Cash-in-Hand", "opening": ""},
                   "petrol": {"name": "Petrol", "group": "Indirect Expenses", "opening": ""}},
                  [{"vtype": "Payment", "number": "101", "date": "2024-02-01"}])
    report = ModelImportReport(file="x")
    tools = TallyTools(lab, report)
    led = tools.create_ledger(LedgerArgs(name="National Traders", group="Sundry Debtors"))
    assert led["ok"] is False and led["needs_ca"] is True
    vch = tools.create_voucher(VoucherArgs(date="2023-04-01", voucher_type="Payment", number="101", entries=[
        EntryArgs(ledger="Cash", amount="1000", side="Cr"), EntryArgs(ledger="Petrol", amount="1000", side="Dr")]))
    assert vch["ok"] is False and vch["needs_ca"] is True and "Don't change its number" in vch["message"]
    assert lab.posted == [] and len(report.flags) == 2


# ---- tuning round 3 (2026-11-15): guards for the mistakes Ministral made in runs 5-7

from ca_ai.bench.model_agent import SheetFacts, unfixed_errors
from ca_ai.agent import AgentStep


def _facts():
    f = SheetFacts(headers=["Name", "Group Name", "Alias", "Voucher Date", "Sales Amount", "CGST"])
    for text, head in (("Standard Charterd bank", "Name"), ("Kavita Singh", "Name"), ("कविता सिंह", "Alias")):
        f.texts.setdefault(text.casefold(), set()).add(head)
        f.originals[text.casefold()] = text
    f.dates = {date(2023, 4, 1), date(2023, 4, 10)}
    return f


def test_names_must_be_copied_exactly():
    f = _facts()
    assert f.name_problem("Standard Charterd bank") is None
    problem = f.name_problem("Standard Chartered Bank")
    assert "no name" in problem and "'Standard Charterd bank'" in problem
    assert "Alias column" in f.name_problem("कविता सिंह")
    assert f.name_problem("Sales") is None and f.name_problem("CGST") is None  # column headers name ledgers too


def test_tools_refuse_made_up_dates_groups_and_names():
    lab = FakeLab({"cash": {"name": "Cash", "group": "Cash-in-Hand", "opening": ""},
                   "petrol": {"name": "Petrol", "group": "Indirect Expenses", "opening": ""}})
    tools = TallyTools(lab, ModelImportReport(file="x"), sheet=_facts())
    moved = tools.create_voucher(VoucherArgs(date="2023-04-02", voucher_type="Payment", number="22", entries=[
        EntryArgs(ledger="Cash", amount="1", side="Cr"), EntryArgs(ledger="Petrol", amount="1", side="Dr")]))
    assert moved["ok"] is False and "no date 2023-04-02" in moved["error"]
    refused = tools.create_voucher(VoucherArgs(date="2023-04-10", voucher_type="Payment", number="22", entries=[
        EntryArgs(ledger="Cash", amount="1", side="Cr"), EntryArgs(ledger="Petrol", amount="1", side="Dr")]))
    assert refused.get("left_out") is True  # a real sheet date: the tool, not the model, applies educational mode
    bad_group = tools.create_ledger(LedgerArgs(name="Kavita Singh", group="Finance Costs"))
    assert bad_group["ok"] is False and "Indirect Expenses" in bad_group["error"]
    assert tools.create_ledger(LedgerArgs(name="कविता सिंह", group="Sundry Debtors"))["ok"] is False
    assert tools.create_ledger(LedgerArgs(name="Kavita Singh", group="sundry debtors", aliases=["कविता सिंह"]))["ok"]
    assert len(lab.posted) == 1


def test_unfixed_errors_are_found_and_fixed_ones_are_not():
    steps = [AgentStep("create_ledger", {"name": "A"}, {"ok": False, "error": "x"}),
             AgentStep("create_ledger", {"name": "A"}, {"ok": True}),
             AgentStep("create_ledger", {"name": "B"}, {"ok": False, "error": "no group"}),
             AgentStep("create_voucher", {"voucher_type": "Payment", "number": "1"}, {"ok": False, "left_out": True}),
             AgentStep("create_voucher", {"voucher_type": "Payment", "number": "2"}, {"ok": False, "needs_ca": True})]
    out = unfixed_errors(steps)
    assert len(out) == 1 and '"B"' in out[0]


# ---- fixes of 2026-11-17 (Harsh: "first fix any ledger changes and any problem")

from ca_ai.bench.model_agent import skipped_ledgers


def _lab():
    return FakeLab({"cash": {"name": "Cash", "group": "Cash-in-Hand", "opening": ""},
                    "petrol": {"name": "Petrol", "group": "Indirect Expenses", "opening": ""},
                    "cgst": {"name": "CGST", "group": "Duties & Taxes", "opening": ""},
                    "hdfc bank": {"name": "HDFC Bank", "group": "Bank Accounts", "opening": ""}})


def test_unknown_argument_names_are_refused_not_dropped():
    from ca_ai.agent import ToolRegistry  # noqa: F401  (the registry turns validation errors into tool replies)
    tools = TallyTools(_lab(), ModelImportReport(file="x"))
    reply = tools.registry().call("create_voucher", {
        "date": "2023-04-01", "voucher_type": "Payment", "number": "1",
        "entries": [{"ledger": "Petrol", "amount": "1", "side": "Dr"},
                    {"ledger": "HDFC Bank", "amount": "1", "side": "Cr", "transaction_type": "Cheque/DD"}]})
    assert "error" in reply and "transaction_type" in reply["error"]


def test_an_alias_that_is_another_ledgers_name_is_left_out_and_flagged():
    lab = _lab()
    report = ModelImportReport(file="x")
    out = TallyTools(lab, report).create_ledger(LedgerArgs(name="Tax - CGST @ 9 %", group="Duties & Taxes",
                                                           aliases=["CGST", "Central GST"]))
    assert out["ok"] and len(lab.posted) == 1
    xml = lab.posted[0][1]
    assert "<NAME>Central GST</NAME>" in xml and "<NAME>CGST</NAME>" not in xml
    assert any("alias CGST left out" in f for f in report.flags)


def test_payment_must_credit_and_receipt_must_debit_cash_or_bank():
    tools = TallyTools(_lab(), ModelImportReport(file="x"))
    backwards = tools.create_voucher(VoucherArgs(date="2023-04-01", voucher_type="Payment", number="1", entries=[
        EntryArgs(ledger="Cash", amount="1000", side="Dr"), EntryArgs(ledger="Petrol", amount="1000", side="Cr")]))
    assert backwards["ok"] is False and "must be credited (Cr)" in backwards["error"]
    right = tools.create_voucher(VoucherArgs(date="2023-04-01", voucher_type="Payment", number="1", entries=[
        EntryArgs(ledger="Cash", amount="1000", side="Cr"), EntryArgs(ledger="Petrol", amount="1000", side="Dr")]))
    assert right["ok"] is True
    receipt = tools.create_voucher(VoucherArgs(date="2023-04-02", voucher_type="Receipt", number="2", entries=[
        EntryArgs(ledger="HDFC Bank", amount="50", side="Cr"), EntryArgs(ledger="Petrol", amount="50", side="Dr")]))
    assert receipt["ok"] is False and "must be debited (Dr)" in receipt["error"]


def test_a_ledger_sheet_entry_that_already_exists_but_was_never_sent_is_caught():
    facts = SheetFacts(headers=["Name", "Under"])
    for text in ("HDFC Bank", "ICICI Bank", "Bank Accounts"):
        facts.texts[text.casefold()] = {"Name"}
    steps = [AgentStep("list_ledgers", {}, {"ledgers": []}),
             AgentStep("create_ledger", {"name": "ICICI Bank", "group": "Bank Accounts"}, {"ok": True})]
    out = skipped_ledgers(steps, facts, _lab())
    assert len(out) == 1 and "'HDFC Bank'" in out[0]
    facts.dates = {date(2023, 4, 1)}  # a voucher sheet names existing ledgers on purpose
    assert skipped_ledgers(steps, facts, _lab()) == []
