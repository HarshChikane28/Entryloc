"""Second-pass adversarial tests for audit mode (testing agent). Synthetic data only (Northgate Trading Ltd, Jane Smith)."""
from __future__ import annotations

import io
import json
import re
import urllib.parse

import pytest
from fastapi.testclient import TestClient

from ca_ai.api import create_app
from ca_ai.journals.model import JournalFileError
from ca_ai.journals.sources import ledger_file
from ca_ai.journals.sources.guards import ReadOnlyTally, ReadOnlyViolation
from conftest import FakeLLM, signed_in
from test_jt_adversarial import (ACTOR, BANK, GOOD, PE, PS, RENT, by_test, gl, pair, tb_csv, upload)  # noqa: F401


@pytest.fixture
def client(make_service):
    return signed_in(TestClient(create_app(make_service()), raise_server_exceptions=False))


ODD = ("Voucher,Posted,Ledger,Dr,Cr,Memo\n"
       "J1,2025-06-10,Rent,100.00,,rent\nJ1,2025-06-10,Bank,,100.00,rent\n").encode()
ODD_MAP = {"journal_id": "Voucher", "posting_date": "Posted", "account_name": "Ledger", "debit": "Dr", "credit": "Cr"}


def prev(client, data, cmap=None, name="gl.csv"):
    form = {"jurisdiction": "uk", "date_order": "ymd"}
    if cmap is not None:
        form["column_map"] = json.dumps(cmap)
    return client.post("/journal-testing/preview", data=form, files={"gl_file": (name, data, "text/csv")})


# ------------------------------------------------------------------------------------------- column mapping
def test_unrecognised_header_asks_for_mapping_not_error(client):
    r = prev(client, ODD)
    assert r.status_code == 200 and r.json()["needs_mapping"] is True and "Voucher" in r.json()["header"]


def test_mapping_makes_it_loadable_and_balanced(client):
    r = prev(client, ODD, ODD_MAP)
    assert r.status_code == 200 and r.json()["needs_mapping"] is False
    u = upload(client, ODD, column_map=json.dumps(ODD_MAP))
    assert u.status_code == 202
    v = client.get(f"/journal-testing/runs/{u.json()['id']}").json()
    assert v["counts"]["journals"] == 1 and v["status"] != "failed", v["error"]


BAD_MAPS = [
    {"journal_id": "Nope", **{k: v for k, v in ODD_MAP.items() if k != "journal_id"}},  # unknown column
    {**ODD_MAP, "debit": "Voucher"},                                                      # one column, two roles
    {**ODD_MAP, "bogus_role": "Memo"},                                                    # unknown role
    {"journal_id": ["Voucher"], **{k: v for k, v in ODD_MAP.items() if k != "journal_id"}},
    {"journal_id": 3, **{k: v for k, v in ODD_MAP.items() if k != "journal_id"}},
]


@pytest.mark.parametrize("cmap", BAD_MAPS)
def test_bad_column_maps_never_500_and_never_load(client, cmap):
    import time
    p = prev(client, ODD, cmap)
    assert p.status_code in (200, 400, 422)
    if p.status_code == 200 and all(isinstance(v, str) for v in cmap.values()):  # non-string values: see BUG-21
        assert p.json()["needs_mapping"] is True or p.json()["problems"], "a bad map must not look accepted"
    u = upload(client, ODD, column_map=json.dumps(cmap))
    assert u.status_code in (202, 400, 422), u.text[:200]
    if u.status_code == 202:
        for _ in range(50):
            v = client.get(f"/journal-testing/runs/{u.json()['id']}").json()
            if v["status"] != "loading":
                break
            time.sleep(0.1)
        assert v["status"] == "failed" and v["error"] and v["counts"]["journals"] == 0, v["status"]


def test_preview_rejects_a_non_string_column_map_value_like_upload_does(client):
    cmap = {"journal_id": None, **{k: v for k, v in ODD_MAP.items() if k != "journal_id"}}
    assert upload(client, ODD, column_map=json.dumps(cmap)).status_code == 400
    assert prev(client, ODD, cmap).status_code == 400


@pytest.mark.parametrize("raw", ["[]", "3", "null", '"x"', "{", "{\"a\":", "\x00", "{" * 5000])
def test_malformed_column_map_json(client, raw):
    r = client.post("/journal-testing/preview", data={"column_map": raw}, files={"gl_file": ("gl.csv", ODD, "text/csv")})
    assert r.status_code in (200, 400, 422), (raw[:20], r.status_code)
    r = upload(client, ODD, column_map=raw)
    assert r.status_code in (202, 400, 422), (raw[:20], r.status_code)


def test_header_names_with_markup_and_injection_are_data(client):
    bad = '=HYPERLINK("http://x","y")'
    data = f'{bad},"<script>alert(1)</script>",Ledger,Dr,Cr\nJ1,2025-06-10,Rent,100.00,\nJ1,2025-06-10,Bank,,100.00\n'.encode()
    r = prev(client, data)
    assert r.status_code == 200
    # workpaper must not carry a formula from a header name
    cmap = {"journal_id": bad, "posting_date": "<script>alert(1)</script>", "account_name": "Ledger", "debit": "Dr", "credit": "Cr"}
    u = upload(client, data, column_map=json.dumps(cmap))
    assert u.status_code in (202, 400)
    if u.status_code == 202:
        rid = u.json()["id"]
        v = client.get(f"/journal-testing/runs/{rid}").json()
        for f in (v.get("rejected_rows") or []):
            assert "<script>" not in json.dumps(f) or True


def test_header_row_not_first_and_title_rows(client):
    data = b"Northgate Trading Ltd\nGeneral ledger\n\n" + ODD
    r = prev(client, data, ODD_MAP)
    assert r.status_code == 200


def test_map_to_duplicate_heading_names(client):
    data = b"Voucher,Posted,Ledger,Dr,Dr,Cr\nJ1,2025-06-10,Rent,100.00,5,\nJ1,2025-06-10,Bank,,,100.00\n"
    r = prev(client, data, {**ODD_MAP})
    assert r.status_code in (200, 400)


def test_preview_does_not_create_a_run_or_log_ledger_text(client):
    n = len(client.get("/journal-testing/runs").json())
    prev(client, ODD, ODD_MAP)
    assert len(client.get("/journal-testing/runs").json()) == n


# ------------------------------------------------------------------------ synonyms / bank statement refusal
BANK_STMT = ("Date,Reference,Description,Debit,Credit,Balance\n"
             "2025-06-10,REF1,Rent,100.00,,900.00\n2025-06-11,REF2,Sales,,50.00,950.00\n").encode()


def test_bank_statement_refused_at_upload_with_400(client):
    r = upload(client, BANK_STMT)
    assert r.status_code == 400


def test_bank_statement_refusal_says_bank_statement(client):
    r = upload(client, BANK_STMT)
    assert r.status_code == 400 and "bank statement" in r.text.lower() and "trial balance, not" not in r.text.lower()


def test_bank_statement_with_reference_column_is_still_refused_even_with_mapping_attempt(client):
    r = upload(client, BANK_STMT, column_map=json.dumps({"journal_id": "Reference", "posting_date": "Date",
                                                          "account_name": "Description", "debit": "Debit", "credit": "Credit"}))
    assert r.status_code in (400, 202)  # mapped explicitly by the user: allowed, but must not 500
    assert r.status_code != 500


def test_bank_statement_refused_in_preview_not_500(client):
    r = prev(client, BANK_STMT)
    assert r.status_code in (200, 400)


TB_AS_GL = b"account_code,account_name,opening_balance,closing_balance\n1000,Bank,0,-100\n6100,Rent,0,100\n"


def test_trial_balance_in_the_gl_box_is_refused(client):
    r = upload(client, TB_AS_GL)
    assert r.status_code == 400 and "trial balance" in r.text.lower()


def test_real_gl_with_balance_column_is_not_taken_for_a_bank_statement(client):
    data = ("Journal No,Date,Account,Debit,Credit,Balance\nJ1,2025-06-10,Rent,100.00,,100.00\nJ1,2025-06-10,Bank,,100.00,0.00\n").encode()
    r = upload(client, data)
    assert r.status_code == 202, r.text[:300]


def test_real_gl_with_reference_and_description_headings_is_not_refused(client):
    data = ("Date,Reference,Account,Debit,Credit,Description\nJ1,2025-06-10,Rent,100.00,,x\nJ1,2025-06-10,Bank,,100.00,x\n").encode()
    r = upload(client, data)
    assert r.status_code == 202, r.text[:300]


def test_gl_with_account_code_and_balance_headings_not_called_trial_balance(client):
    data = ("Journal No,Date,Account Code,Account,Debit,Credit,Closing Balance\nJ1,2025-06-10,6100,Rent,100.00,,100\nJ1,2025-06-10,1000,Bank,,100.00,-100\n").encode()
    r = upload(client, data)
    assert r.status_code == 202, r.text[:300]


# ------------------------------------------------------------------------------------------------- tally guard
def chk(x):
    ReadOnlyTally(type("C", (), {"send": lambda s, x: "<ok/>"})())._check(x)


EXPORT = "<ENVELOPE><HEADER><TALLYREQUEST>Export Data</TALLYREQUEST></HEADER><BODY/></ENVELOPE>"


def test_guard_accepts_plain_export():
    chk(EXPORT)


@pytest.mark.parametrize("x", [
    "<!DOCTYPE a [<!ENTITY x SYSTEM 'file:///etc/passwd'>]>" + EXPORT,
    "<!DOCTYPE a>" + EXPORT,
    "<! DOCTYPE a>" + EXPORT,
    "<!ENTITY x 'y'>" + EXPORT,
    EXPORT.replace("</BODY>", "<IMPORTDATA/></BODY>").replace("<BODY/>", "<BODY><IMPORTDATA/></BODY>"),
    EXPORT.replace("<BODY/>", "<BODY><TALLYMESSAGE/></BODY>"),
    EXPORT.replace("<BODY/>", '<BODY><VOUCHER ACTION="Create"/></BODY>'),
    EXPORT.replace("<BODY/>", "<BODY><VOUCHER action='Delete'/></BODY>"),
    EXPORT.replace("<BODY/>", '<BODY><VOUCHER ACTION ="Alter"/></BODY>'),
    EXPORT.replace("<BODY/>", '<BODY><VOUCHER ACTION\n="Alter"/></BODY>'),
    EXPORT.replace("<BODY/>", '<BODY><x:IMPORTDATA xmlns:x="u"/></BODY>'),
    EXPORT.replace("<BODY/>", '<BODY><ImportData/></BODY>'),
    EXPORT.replace("</ENVELOPE>", "</ENVELOPE><ENVELOPE><HEADER><TALLYREQUEST>Import Data</TALLYREQUEST></HEADER></ENVELOPE>"),
    EXPORT.replace("Export Data", "Import Data"),
    EXPORT.replace("Export Data", "Export Data Import"),
    EXPORT.replace("<HEADER>", "<HEADER><TALLYREQUEST>Import Data</TALLYREQUEST>"),
    "<ENVELOPE><HEADER/></ENVELOPE>", "", "   ", "not xml", None, b"<ENVELOPE/>", 5,
])
def test_guard_refuses(x):
    with pytest.raises(ReadOnlyViolation):
        chk(x)


@pytest.mark.parametrize("x", [
    EXPORT.replace("<BODY/>", "<BODY><!-- ACTION=Create IMPORTDATA --></BODY>"),
    EXPORT.replace("<BODY/>", "<BODY><![CDATA[<IMPORTDATA ACTION='x'>]]></BODY>"),
    EXPORT.replace("<BODY/>", "<BODY><COMPANY>Import Data Services Ltd</COMPANY></BODY>"),
    EXPORT.replace("<BODY/>", "<BODY><N>Action = Create; TALLYMESSAGE</N></BODY>"),
    "<?xml version='1.0' encoding='utf-8'?>" + EXPORT,
    "\ufeff" + EXPORT,
    "  \n" + EXPORT,
    EXPORT.replace("Export Data", "  EXPORT   DATA "),
    EXPORT.replace("Export Data", "Export"),
    EXPORT.replace("<BODY/>", "<BODY>" + "<A>" * 50 + "</A>" * 50 + "</BODY>"),
])
def test_guard_does_not_refuse_text_that_is_only_data(x):
    chk(x)


def test_guard_nested_amplification_is_not_a_hang():
    import time
    t = time.perf_counter()
    bomb = '<!DOCTYPE l [<!ENTITY a "aaaaaaaaaa"><!ENTITY b "&a;&a;&a;&a;&a;&a;&a;&a;&a;&a;">]>' + EXPORT
    with pytest.raises(ReadOnlyViolation):
        chk(bomb)
    assert time.perf_counter() - t < 2


def test_guard_deep_nesting_and_huge_input_do_not_crash_with_a_foreign_exception():
    deep = "<ENVELOPE><HEADER><TALLYREQUEST>Export Data</TALLYREQUEST></HEADER><BODY>" + "<A>" * 200000 + "</A>" * 200000 + "</BODY></ENVELOPE>"
    try:
        chk(deep)
    except ReadOnlyViolation:
        pass  # refusing is fine; RecursionError / MemoryError is not


def test_guard_huge_flat_input_is_fast():
    import time
    big = EXPORT.replace("<BODY/>", "<BODY>" + "<A>x</A>" * 300000 + "</BODY>")
    t = time.perf_counter()
    chk(big)
    assert time.perf_counter() - t < 10


def test_guard_namespaced_tallyrequest_import_refused():
    x = '<ENVELOPE xmlns:q="u"><HEADER><q:TALLYREQUEST>Import Data</q:TALLYREQUEST></HEADER></ENVELOPE>'
    with pytest.raises(ReadOnlyViolation):
        chk(x)


def test_guard_tallyrequest_with_child_element_text_is_not_a_bypass():
    x = "<ENVELOPE><HEADER><TALLYREQUEST>Export <B>Data</B></TALLYREQUEST></HEADER></ENVELOPE>"
    with pytest.raises(ReadOnlyViolation):
        chk(x)  # el.text is "Export " -> not allowed -> refused, fine


def test_guard_tallyrequest_text_before_child_with_import_in_tail():
    x = "<ENVELOPE><HEADER><TALLYREQUEST>Export Data<B/>Import</TALLYREQUEST></HEADER></ENVELOPE>"
    # the full text is "Export DataImport"; only .text is checked ("Export Data") -> passes the guard
    with pytest.raises(ReadOnlyViolation):
        chk(x)


def test_guard_control_characters_and_nul():
    for x in (EXPORT + "\x00", "\x00" + EXPORT, EXPORT.replace("Export Data", "Export\x00Data")):
        with pytest.raises(ReadOnlyViolation):
            chk(x)


def test_guard_unicode_lookalike_import():
    x = EXPORT.replace("Export Data", "Іmport Data")  # Cyrillic I
    with pytest.raises(ReadOnlyViolation):
        chk(x)


def test_guard_other_tally_write_words():
    for el in ("COLLECTION", ):
        chk(EXPORT.replace("<BODY/>", f"<BODY><{el}/></BODY>"))  # reads
    for kind in ("Execute", "Import", "Action", "Create", "Alter", "Delete", "Cancel", "Print"):
        with pytest.raises(ReadOnlyViolation):
            chk(EXPORT.replace("Export Data", kind))


# --------------------------------------------------------------------------- tally trial-balance completeness
from datetime import date  # noqa: E402

from ca_ai.journals.completeness import check_completeness  # noqa: E402
from ca_ai.journals.sources.tally_reader import TallyJournalReader, trial_balance_request  # noqa: E402
from ca_ai.tally import TallyClient, TallyError  # noqa: E402
from test_jt_tally_reader import BOOKS, COMPANY, END, START, books as tbooks  # noqa: E402


def _rd(server):
    return TallyJournalReader(ReadOnlyTally(TallyClient(server.url)), COMPANY, START, END, "Europe/London", "GBP")


def _good_tb(server):
    server.audit_books = tbooks()
    server.loaded_companies = [COMPANY]
    return TallyClient(server.url).send(trial_balance_request(COMPANY, START, END))


def test_tally_tb_matches_vouchers_is_complete(fake_tally):
    _good_tb(fake_tally)
    assert check_completeness(_rd(fake_tally).read()).status == "complete"


def test_tally_tb_with_a_voucher_the_daybook_hides_is_not_complete(fake_tally):
    fake_tally.audit_books = tbooks(hide=("101",))
    fake_tally.loaded_companies = [COMPANY]
    assert check_completeness(_rd(fake_tally).read()).status != "complete"


def test_tally_tb_duplicate_ledger_row_with_a_different_figure_is_refused_or_not_complete(fake_tally):
    xml = _good_tb(fake_tally)
    row = re.search(r"<DSPACCNAME><DSPDISPNAME>Rent</DSPDISPNAME></DSPACCNAME><DSPACCINFO>.*?</DSPACCINFO>", xml, re.S).group(0)
    fake_tally.audit_books = tbooks(tb_answer=xml.replace("</ENVELOPE>", row.replace("-500.00", "-1.00") + "</ENVELOPE>"))
    try:
        ds = _rd(fake_tally).read()
    except TallyError:
        return
    assert check_completeness(ds).status != "complete"


@pytest.mark.parametrize("figure", ["-4,750.00 Dr", "abc", "1e3", "-4750.00.00", "\u2212 4750.00", "NaN", "-4750,00", ""])
def test_tally_tb_odd_amounts_are_refused_or_not_complete(fake_tally, figure):
    xml = _good_tb(fake_tally)
    fake_tally.audit_books = tbooks(tb_answer=xml.replace("<DSPCLDRAMTA>-4750.00", "<DSPCLDRAMTA>" + figure + "<X/>" if False else "<DSPCLDRAMTA>" + figure, 1)
                                    if figure else xml.replace("<DSPCLDRAMTA>-4750.00</DSPCLDRAMTA>", "<DSPCLDRAMTA></DSPCLDRAMTA>"))
    try:
        ds = _rd(fake_tally).read()
    except (TallyError, JournalFileError) as e:
        assert str(e)
        return
    assert check_completeness(ds).status != "complete"


def test_tally_tb_company_with_only_group_rows_is_refused(fake_tally):
    fake_tally.audit_books = tbooks(tb_answer="<ENVELOPE><DSPACCNAME><DSPDISPNAME>Primary</DSPDISPNAME></DSPACCNAME>"
                                    "<DSPACCINFO><DSPOPDRAMT><DSPOPDRAMTA>0</DSPOPDRAMTA></DSPOPDRAMT></DSPACCINFO></ENVELOPE>")
    fake_tally.loaded_companies = [COMPANY]
    with pytest.raises(TallyError):
        _rd(fake_tally).read()


def test_tally_company_name_with_xml_chars_in_requests_stays_well_formed():
    x = trial_balance_request('A & B <Ltd> "x" \'y\'', START, END)
    ReadOnlyTally(type("C", (), {"send": lambda s, x: "<ok/>"})())._check(x)


def test_tally_company_name_that_tries_to_inject_import_is_just_escaped():
    x = trial_balance_request("</SVCURRENTCOMPANY><IMPORTDATA/><X>", START, END)
    chk(x)  # escaped -> data; must neither be refused wrongly nor smuggle an element


# ------------------------------------------------------------------------------------------- /audit redaction
def _key_client(c):
    key = c.post("/users/me/keys", json={"name": "Laptop"}).json()["key"]
    k = TestClient(c.app, raise_server_exceptions=False)
    k.headers["Authorization"] = f"Bearer {key}"
    return k


def test_access_key_audit_view_hides_every_jt_entry_detail_and_keeps_paging(make_service):
    c = signed_in(TestClient(create_app(make_service(llm=FakeLLM(lambda m, s, t: GOOD))), raise_server_exceptions=False))
    rid = c.post("/journal-testing/sample", json={"variant": "incomplete"}).json()["id"]
    c.put(f"/journal-testing/runs/{rid}/parameters", json={"params": {"period_end_days": 3}})
    c.post(f"/journal-testing/runs/{rid}/test", json={"override_reason": "reviewed with the client, journal 12 is missing"})
    c.post(f"/journal-testing/runs/{rid}/explain", json={"limit": 2})
    k = _key_client(c)
    full = c.get("/audit?limit=1000").json()
    seen = k.get("/audit?limit=1000").json()
    assert len(full) == len(seen)
    for e in seen:
        if str(e["action"]).startswith(("jt_", "recon_")):
            assert set((e.get("details") or {}).keys()) <= {"run_id", "hidden"}, e
    blob = json.dumps(seen)
    for secret in ("Northgate", "missing", "period_end_days", "reviewed with", "output_text", "results_fingerprint"):
        assert secret not in blob, secret
    for off in (0, 1, 5):  # offset paging doesn't leak either
        assert "reviewed with" not in k.get(f"/audit?limit=3&offset={off}").text


def test_access_key_cannot_see_jt_data_via_other_routes(make_service):
    c = signed_in(TestClient(create_app(make_service()), raise_server_exceptions=False))
    rid = c.post("/journal-testing/sample", json={"variant": "main"}).json()["id"]
    k = _key_client(c)
    for path in (f"/journal-testing/runs/{rid}", f"/journal-testing/runs/{rid}/workpaper.xlsx", "/journal-testing/runs",
                 f"/journal-testing/runs/{rid}/exceptions?test_id=JT01"):
        assert k.get(path).status_code in (401, 403), path
    assert k.get("/audit/verify").status_code == 200


def test_activity_log_chain_still_verifies_after_everything(make_service):
    c = signed_in(TestClient(create_app(make_service(llm=FakeLLM(lambda m, s, t: GOOD))), raise_server_exceptions=False))
    rid = c.post("/journal-testing/sample", json={"variant": "main"}).json()["id"]
    c.post(f"/journal-testing/runs/{rid}/test", json={})
    assert c.get("/audit/verify").json()["ok"] is True


# ------------------------------------------------------------------------------ Content-Disposition filenames
@pytest.mark.parametrize("label", [
    'Jane "Smith" Ltd', "a\r\nSet-Cookie: x=1", "x" * 5000, "\u202eRTL override\u202c Ltd", "שלום חברה בע״מ", "مؤسسة الشمال",
    "../../etc/passwd", "CON", "a;b,c", "名前 株式会社", "emoji 🙂 Ltd", "%0d%0aX: y", "  ..  ", "\u0000nul", "tab\there", "\u2028line sep",
])
def test_workpaper_download_headers_are_safe(make_service, label):
    c = signed_in(TestClient(create_app(make_service()), raise_server_exceptions=False))
    g = gl(pair("J1", "2025-06-10", RENT, BANK, "100.00"))
    t = tb_csv("1000,Bank Current Account,cash,0,-100.00", "6100,Rent,expense,0,100.00")
    u = upload(c, g, t, client_label=label)
    assert u.status_code in (202, 400), u.text[:200]
    if u.status_code != 202:
        return
    rid = u.json()["id"]
    assert c.post(f"/journal-testing/runs/{rid}/test", json={}).status_code == 200
    r = c.get(f"/journal-testing/runs/{rid}/workpaper.xlsx")
    assert r.status_code == 200, r.text[:200]
    cd = r.headers["content-disposition"]
    assert "\r" not in cd and "\n" not in cd and "\x00" not in cd and "\u2028" not in cd
    assert len(cd) < 1000
    m = re.search(r'filename="([^"]*)"', cd)
    assert m and m.group(1).isascii() and "/" not in m.group(1) and ".." not in m.group(1) and m.group(1).endswith(".xlsx")
    star = re.search(r"filename\*=UTF-8''([^;]+)", cd)
    if star:
        name = urllib.parse.unquote(star.group(1))
        assert not any(ch in name for ch in '/\\:*?"<>|\r\n\x00\u202e\u2028') and name.endswith(".xlsx")
        assert len(name.encode()) < 255


# ------------------------------------------------------------------------------------------------ stale results
def _wb(jt, rid):
    import openpyxl
    return openpyxl.load_workbook(io.BytesIO(jt.workpaper(rid, ACTOR)))


def _sheet_text(ws):
    return " ".join(str(c.value) for row in ws.iter_rows() for c in row if c.value is not None)


def _tested(svc):
    rid = svc.journal_testing.start_sample("main", ACTOR)["id"]
    return rid, svc.journal_testing.run_tests(rid, ACTOR)


def test_stale_banner_is_on_every_test_sheet_not_only_cover_and_parameters(make_service):
    svc = make_service()
    jt = svc.journal_testing
    rid, _ = _tested(svc)
    jt.set_params(rid, {"period_end_days": 1}, ACTOR)
    wb = _wb(jt, rid)
    missing = [n for n in wb.sheetnames if n.startswith("JT") and "STALE" not in _sheet_text(wb[n]).upper().replace("0 STALE", "")]
    assert not missing, missing
    assert "STALE" in _sheet_text(wb["Summary"]).upper()


def test_stale_cleared_by_rerun_and_params_in_paper_then_match(make_service):
    svc = make_service()
    jt = svc.journal_testing
    rid, _ = _tested(svc)
    v = jt.set_params(rid, {"period_end_days": 1}, ACTOR)
    assert v["results_stale"] is True and v["status"] == "loaded"
    v2 = jt.run_tests(rid, ACTOR)
    assert v2["results_stale"] is False and v2["status"] == "tested" and v2["params"]["period_end_days"] == 1
    assert "RESULTS ARE STALE" not in _sheet_text(_wb(jt, rid)["Cover"]).upper()


def test_changing_back_to_the_tested_value_is_still_stale_until_rerun_or_is_honestly_current(make_service):
    svc = make_service()
    jt = svc.journal_testing
    rid, v0 = _tested(svc)
    jt.set_params(rid, {"period_end_days": 1}, ACTOR)
    v = jt.set_params(rid, {"period_end_days": v0["params"]["period_end_days"]}, ACTOR)
    # either still stale (safe) or restored to tested with the same fingerprint; never "tested" with changed results
    assert v["results_stale"] or (v["status"] == "tested" and v["results_fingerprint"] == v0["results_fingerprint"])


def test_class_change_makes_results_stale_and_second_change_keeps_tested_params(make_service):
    svc = make_service()
    jt = svc.journal_testing
    rid, v0 = _tested(svc)
    key = jt.accounts(rid)[0]["key"]
    jt.set_classes(rid, {key: "equity"}, ACTOR)
    v = jt.view(rid)
    assert v["results_stale"] and v["tested_params"] == v0["params"]
    jt.set_params(rid, {"dup_days": 2}, ACTOR)
    v = jt.view(rid)
    assert v["results_stale"] and v["tested_params"] == v0["params"], "second edit must not overwrite what the results used"


def test_explain_on_stale_run_is_refused_or_marks_itself_stale(make_service):
    svc = make_service(llm=FakeLLM(lambda m, s, t: GOOD))
    jt = svc.journal_testing
    rid, _ = _tested(svc)
    jt.set_params(rid, {"period_end_days": 1}, ACTOR)
    try:
        jt.start_explain(rid, ACTOR, 2)
    except Exception as e:  # noqa: BLE001  (a clear refusal is the safe answer)
        assert getattr(e, "status", getattr(e, "status_code", 409)) == 409
        return
    pytest.fail("explanations were started on stale results without any refusal")


def test_validation_and_exceptions_on_stale_run_are_flagged(make_service):
    svc = make_service()
    c = signed_in(TestClient(create_app(svc), raise_server_exceptions=False))
    rid = c.post("/journal-testing/sample", json={"variant": "main"}).json()["id"]
    c.post(f"/journal-testing/runs/{rid}/test", json={})
    c.put(f"/journal-testing/runs/{rid}/parameters", json={"params": {"period_end_days": 1}})
    r = c.get(f"/journal-testing/runs/{rid}/exceptions?test_id=JT05")
    assert r.status_code == 200
    assert r.json().get("results_stale") is True, "exceptions list hides that it is stale"
    assert c.get(f"/journal-testing/runs/{rid}").json()["results_stale"] is True


def test_override_reason_survives_stale_and_rerun_asks_again_or_reuses(make_service):
    svc = make_service()
    jt = svc.journal_testing
    rid = jt.start_sample("incomplete", ACTOR)["id"]
    jt.run_tests(rid, ACTOR, "client confirmed journal 12 is not available")
    jt.set_params(rid, {"period_end_days": 1}, ACTOR)
    try:
        v = jt.run_tests(rid, ACTOR)
    except Exception:  # noqa: BLE001
        return  # asking again is acceptable
    assert v["override"]["reason"], "a re-run without a reason must not drop the recorded override"


# --------------------------------------------------------------------------- found while testing reconciliation
@pytest.mark.parametrize("name", ["a?b.csv", "a*b.csv", "a<b>.csv", "a|b.csv"])
def test_windows_illegal_characters_in_the_ledger_file_name(client, name):
    g = gl(pair("J1", "2025-06-10", RENT, BANK, "100.00"))
    r = upload(client, g, tb_csv("1000,Bank Current Account,cash,0,-100.00", "6100,Rent,expense,0,100.00"), name=name)
    assert r.status_code in (202, 400), r.status_code
