"""Tally connector: XML over HTTP to TallyPrime on this PC (turn on its XML server, port 9000, in
Tally's Connectivity settings). Vouchers go to the shadow company first; the live company only after
CA approval. To verify against a real TallyPrime: REMOTEID-based rollback and bank allocations.
"""
from __future__ import annotations

import html
import re
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
from dataclasses import asdict, dataclass, field
from typing import Sequence
from xml.sax.saxutils import escape

from .config import LOCAL_OPENER, require_loopback
from .ledgers import Ledger
from .vouchers import Voucher


class TallyError(RuntimeError):
    """TallyPrime couldn't be reached or gave an answer we can't read."""


def _tally_amount(amount) -> str:
    # Tally's sign convention: a debit is negative with ISDEEMEDPOSITIVE=Yes; a credit is positive with No.
    return f"{-amount:.2f}"


def vouchers_xml(company: str, vouchers: Sequence[Voucher], remote_id_prefix: str | None = None) -> str:
    envelope = ET.Element("ENVELOPE")
    ET.SubElement(ET.SubElement(envelope, "HEADER"), "TALLYREQUEST").text = "Import Data"
    import_data = ET.SubElement(ET.SubElement(envelope, "BODY"), "IMPORTDATA")
    desc = ET.SubElement(import_data, "REQUESTDESC")
    ET.SubElement(desc, "REPORTNAME").text = "Vouchers"
    ET.SubElement(ET.SubElement(desc, "STATICVARIABLES"), "SVCURRENTCOMPANY").text = company
    data = ET.SubElement(import_data, "REQUESTDATA")
    for v in vouchers:
        attrs = {"VCHTYPE": v.vtype, "ACTION": "Create", "OBJVIEW": "Accounting Voucher View"}
        if remote_id_prefix and v.line_no is not None:
            attrs["REMOTEID"] = f"{remote_id_prefix}-{v.line_no}"
        voucher = ET.SubElement(ET.SubElement(data, "TALLYMESSAGE"), "VOUCHER", attrs)
        ET.SubElement(voucher, "DATE").text = v.date.strftime("%Y%m%d")
        ET.SubElement(voucher, "VOUCHERTYPENAME").text = v.vtype
        if v.number:
            ET.SubElement(voucher, "VOUCHERNUMBER").text = v.number
        ET.SubElement(voucher, "NARRATION").text = v.narration
        ET.SubElement(voucher, "PERSISTEDVIEW").text = "Accounting Voucher View"
        for e in v.entries:
            entry = ET.SubElement(voucher, "ALLLEDGERENTRIES.LIST")
            ET.SubElement(entry, "LEDGERNAME").text = e.ledger
            ET.SubElement(entry, "ISDEEMEDPOSITIVE").text = "Yes" if e.amount > 0 else "No"
            ET.SubElement(entry, "AMOUNT").text = _tally_amount(e.amount)
    return ET.tostring(envelope, encoding="unicode")


def ledgers_request_xml(company: str) -> str:
    return (
        "<ENVELOPE><HEADER><VERSION>1</VERSION><TALLYREQUEST>Export</TALLYREQUEST><TYPE>Collection</TYPE>"
        "<ID>CaAiLedgers</ID></HEADER><BODY><DESC><STATICVARIABLES>"
        f"<SVCURRENTCOMPANY>{escape(company)}</SVCURRENTCOMPANY><SVEXPORTFORMAT>$$SysName:XML</SVEXPORTFORMAT>"
        "</STATICVARIABLES><TDL><TDLMESSAGE><COLLECTION NAME=\"CaAiLedgers\" ISMODIFY=\"No\">"
        "<TYPE>Ledger</TYPE><FETCH>NAME, PARENT</FETCH></COLLECTION></TDLMESSAGE></TDL></DESC></BODY></ENVELOPE>"
    )


_BAD_CHAR_REF = re.compile(r"&#(x[0-9a-fA-F]+|[0-9]+);")
_BAD_CHARS = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")


def sanitize(text: str) -> str:
    """Tally sometimes sends control characters (e.g. &#4;) that aren't legal XML."""
    def keep(match: re.Match) -> str:
        ref = match.group(1)
        code = int(ref[1:], 16) if ref[0] in "xX" else int(ref)
        return match.group(0) if code >= 32 or code in (9, 10, 13) else ""
    return _BAD_CHARS.sub("", _BAD_CHAR_REF.sub(keep, text))


@dataclass
class ImportOutcome:
    created: int = 0
    altered: int = 0
    deleted: int = 0
    ignored: int = 0
    errors: int = 0
    exceptions: int = 0
    cancelled: int = 0
    line_errors: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return self.errors == 0 and self.exceptions == 0 and not self.line_errors

    def as_dict(self) -> dict:
        return {**asdict(self), "ok": self.ok}


def parse_import_response(text: str) -> ImportOutcome:
    """Read Tally's import result. Uses tag searches, so it works across TallyPrime versions' layouts."""
    clean = sanitize(text)
    outcome = ImportOutcome()
    for name in ("created", "altered", "deleted", "ignored", "errors", "exceptions", "cancelled"):
        m = re.search(rf"<{name.upper()}>\s*(-?\d+)\s*</{name.upper()}>", clean)
        if m:
            setattr(outcome, name, int(m.group(1)))
    outcome.line_errors = [html.unescape(e).strip() for e in re.findall(r"<LINEERROR>(.*?)</LINEERROR>", clean, re.S)]
    if not re.search(r"<(CREATED|ERRORS|LINEERROR)>", clean):
        raise TallyError(f"unexpected answer from Tally: {clean[:200]!r}")
    return outcome


def parse_ledgers(text: str) -> list[Ledger]:
    try:
        root = ET.fromstring(sanitize(text))
    except ET.ParseError as e:
        raise TallyError(f"can't read Tally's ledger list: {e}") from None
    out = []
    for el in root.iter("LEDGER"):
        name = (el.get("NAME") or el.findtext("NAME") or "").strip()
        if name:
            out.append(Ledger(name, (el.findtext("PARENT") or "").strip()))
    return out


def _decode(raw: bytes) -> str:
    if raw.startswith((b"\xff\xfe", b"\xfe\xff")):
        return raw.decode("utf-16")
    return raw.decode("utf-8", errors="replace")


class TallyClient:
    def __init__(self, url: str = "http://127.0.0.1:9000", timeout: float = 120):
        self.url = require_loopback(url)
        self.timeout = timeout

    def _send(self, xml: str | None, timeout: float | None = None) -> str:
        data = None if xml is None else xml.encode("utf-8")
        req = urllib.request.Request(self.url, data=data, headers={"Content-Type": "text/xml; charset=utf-8"})
        try:
            with LOCAL_OPENER.open(req, timeout=timeout or self.timeout) as resp:
                return _decode(resp.read())
        except (urllib.error.URLError, TimeoutError, ConnectionError, OSError) as e:
            raise TallyError(f"can't reach TallyPrime at {self.url} ({e}); is Tally open, with its XML server "
                             "turned on in the Connectivity settings?") from None

    def send(self, xml: str) -> str:
        """Send one XML request to Tally and return its answer as text."""
        return self._send(xml)

    def is_running(self) -> bool:
        try:
            return "running" in self._send(None, timeout=3).lower()
        except TallyError:
            return False

    def fetch_ledgers(self, company: str) -> list[Ledger]:
        return parse_ledgers(self._send(ledgers_request_xml(company)))

    def books_from(self, company: str) -> str:
        """The company's books-beginning date (YYYYMMDD). Ledger details such as GST and mailing details need it
        as their 'applicable from' date. Asks without naming a company, so it works for any open company."""
        xml = ("<ENVELOPE><HEADER><VERSION>1</VERSION><TALLYREQUEST>Export</TALLYREQUEST><TYPE>Collection</TYPE>"
               "<ID>CaAiCompanies</ID></HEADER><BODY><DESC><STATICVARIABLES><SVEXPORTFORMAT>$$SysName:XML"
               "</SVEXPORTFORMAT></STATICVARIABLES><TDL><TDLMESSAGE><COLLECTION NAME=\"CaAiCompanies\" "
               "ISMODIFY=\"No\"><TYPE>Company</TYPE><FETCH>NAME, BOOKSFROM</FETCH></COLLECTION></TDLMESSAGE>"
               "</TDL></DESC></BODY></ENVELOPE>")
        try:
            root = ET.fromstring(sanitize(self._send(xml)))
        except ET.ParseError as e:
            raise TallyError(f"can't read Tally's company list: {e}") from None
        for el in root.iter("COMPANY"):
            if " ".join((el.get("NAME") or "").split()).casefold() == " ".join(company.split()).casefold():
                value = "".join((el.findtext("BOOKSFROM") or "").split())
                if value:
                    return value
        raise TallyError(f"the Tally company {company!r} isn't open in TallyPrime")

    def loaded_companies(self) -> dict[str, str]:
        """Companies open in TallyPrime right now, as {name: books-from date}. Asks without naming a company, so it
        is safe to send at any time (a request naming an unloaded company once seemed to crash TallyPrime)."""
        xml = ("<ENVELOPE><HEADER><VERSION>1</VERSION><TALLYREQUEST>Export</TALLYREQUEST><TYPE>Collection</TYPE>"
               "<ID>CaAiCompanies</ID></HEADER><BODY><DESC><STATICVARIABLES><SVEXPORTFORMAT>$$SysName:XML"
               "</SVEXPORTFORMAT></STATICVARIABLES><TDL><TDLMESSAGE><COLLECTION NAME=\"CaAiCompanies\" ISMODIFY=\"No\">"
               "<TYPE>Company</TYPE><FETCH>NAME, BOOKSFROM</FETCH></COLLECTION></TDLMESSAGE></TDL></DESC></BODY></ENVELOPE>")
        try:
            root = ET.fromstring(sanitize(self._send(xml)))
        except ET.ParseError as e:
            raise TallyError(f"can't read Tally's company list: {e}") from None
        return {" ".join((c.get("NAME") or "").split()): "".join((c.findtext("BOOKSFROM") or "").split())
                for c in root.iter("COMPANY") if c.get("NAME")}

    def voucher_type_settings(self, company: str) -> dict[str, dict]:
        """Each voucher type's numbering: {name: {method: 'Manual' | 'Automatic' | ..., prevent_duplicates: bool}},
        from its Default numbering series."""
        xml = ("<ENVELOPE><HEADER><VERSION>1</VERSION><TALLYREQUEST>Export</TALLYREQUEST><TYPE>Collection</TYPE>"
               "<ID>CaAiVchTypes</ID></HEADER><BODY><DESC><STATICVARIABLES>"
               f"<SVCURRENTCOMPANY>{escape(company)}</SVCURRENTCOMPANY><SVEXPORTFORMAT>$$SysName:XML</SVEXPORTFORMAT>"
               "</STATICVARIABLES><TDL><TDLMESSAGE><COLLECTION NAME=\"CaAiVchTypes\" ISMODIFY=\"No\">"
               "<TYPE>VoucherType</TYPE><FETCH>NAME, NUMBERINGMETHOD, VOUCHERNUMBERSERIES.LIST</FETCH></COLLECTION>"
               "</TDLMESSAGE></TDL></DESC></BODY></ENVELOPE>")
        try:
            root = ET.fromstring(sanitize(self._send(xml)))
        except ET.ParseError as e:
            raise TallyError(f"can't read Tally's voucher types: {e}") from None
        out = {}
        for el in root.iter("VOUCHERTYPE"):
            name = " ".join((el.get("NAME") or "").split())
            series = [s for s in el.iter("VOUCHERNUMBERSERIES.LIST")]
            default = next((s for s in series if (s.findtext("NAME") or "").strip() == "Default"),
                           series[0] if series else None)
            method = ((default.findtext("NUMBERINGMETHOD") if default is not None else None)
                      or el.findtext("NUMBERINGMETHOD") or "").strip()
            prevent = ((default.findtext("PREVENTDUPLICATES") if default is not None else "") or "").strip()
            if name:
                out[name] = {"method": method, "prevent_duplicates": prevent.lower() == "yes"}
        return out

    def voucher_numbers(self, company: str, voucher_type: str, from_date: str, to_date: str = "20991231") -> list[str]:
        """Every number used by one voucher type, through its Voucher Register (a voucher collection only sees
        the current financial year)."""
        xml = ("<ENVELOPE><HEADER><TALLYREQUEST>Export Data</TALLYREQUEST></HEADER><BODY><EXPORTDATA><REQUESTDESC>"
               "<REPORTNAME>Voucher Register</REPORTNAME><STATICVARIABLES>"
               f"<SVCURRENTCOMPANY>{escape(company)}</SVCURRENTCOMPANY><SVFROMDATE>{from_date}</SVFROMDATE>"
               f"<SVTODATE>{to_date}</SVTODATE><SVEXPORTFORMAT>$$SysName:XML</SVEXPORTFORMAT>"
               f"<VOUCHERTYPENAME>{escape(voucher_type)}</VOUCHERTYPENAME></STATICVARIABLES></REQUESTDESC>"
               "</EXPORTDATA></BODY></ENVELOPE>")
        try:
            root = ET.fromstring(sanitize(self._send(xml)))
        except ET.ParseError as e:
            raise TallyError(f"can't read Tally's {voucher_type} register: {e}") from None
        return [" ".join((v.findtext("VOUCHERNUMBER") or "").split()) for v in root.iter("VOUCHER")
                if " ".join((v.findtext("VOUCHERTYPENAME") or voucher_type).split()) == voucher_type]

    def import_masters(self, company: str, body_xml: str) -> ImportOutcome:
        """Import master records (e.g. one LEDGER element) into the named company only."""
        xml = ("<ENVELOPE><HEADER><TALLYREQUEST>Import Data</TALLYREQUEST></HEADER><BODY><IMPORTDATA>"
               "<REQUESTDESC><REPORTNAME>All Masters</REPORTNAME><STATICVARIABLES><SVCURRENTCOMPANY>"
               f"{escape(company)}</SVCURRENTCOMPANY></STATICVARIABLES></REQUESTDESC><REQUESTDATA>"
               f"<TALLYMESSAGE>{body_xml}</TALLYMESSAGE></REQUESTDATA></IMPORTDATA></BODY></ENVELOPE>")
        return parse_import_response(self._send(xml))

    def import_vouchers(self, company: str, vouchers: Sequence[Voucher],
                        remote_id_prefix: str | None = None) -> ImportOutcome:
        return parse_import_response(self._send(vouchers_xml(company, vouchers, remote_id_prefix)))
