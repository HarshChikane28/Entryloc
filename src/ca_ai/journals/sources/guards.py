"""Read-only guarantees. Audit mode and reconciliation only ever receive these wrappers, never the full clients,
so no code path in them can write to a client's books."""
from __future__ import annotations

import re
import xml.etree.ElementTree as ET

from ...quickbooks import QuickBooksClient
from ...tally import TallyClient


class ReadOnlyViolation(RuntimeError):
    """Something tried to send a write (or anything that isn't a plain read) to a client's books."""


_ALLOWED_KINDS = ("export", "export data")
_WRITE_TAGS = ("IMPORTDATA", "TALLYMESSAGE")


class ReadOnlyTally:
    """TallyPrime, reads only. The request is parsed as XML and its structure checked: every TALLYREQUEST must be an
    Export, and no element may be an import (IMPORTDATA, TALLYMESSAGE) or carry an ACTION attribute. Text inside the
    request, such as a company name, is data and is never scanned for words."""

    def __init__(self, client: TallyClient):
        self._client = client

    @staticmethod
    def _check(xml: object) -> None:
        if not isinstance(xml, str):
            raise ReadOnlyViolation("audit mode only sends Export requests to TallyPrime; this request was refused")
        if re.search(r"<!\s*(DOCTYPE|ENTITY)", xml, re.I):
            raise ReadOnlyViolation("audit mode refuses a request that declares a DTD or entities")
        try:
            root = ET.fromstring(xml)
        except ET.ParseError:
            raise ReadOnlyViolation("audit mode only sends well-formed Export requests to TallyPrime; "
                                    "this request was refused") from None
        kinds = []
        for el in root.iter():
            tag = str(el.tag).rsplit("}", 1)[-1].upper()
            if tag in _WRITE_TAGS:
                raise ReadOnlyViolation(f"audit mode never sends data to TallyPrime; the request had a {tag} element "
                                        "and was refused")
            if any(str(k).rsplit("}", 1)[-1].upper() == "ACTION" for k in el.attrib):
                raise ReadOnlyViolation("audit mode never changes data in TallyPrime; the request had an ACTION "
                                        "attribute and was refused")
            if tag == "TALLYREQUEST":
                if len(el):  # a request kind is plain text; child elements are never legitimate
                    raise ReadOnlyViolation("audit mode refuses a TALLYREQUEST that contains other elements")
                kinds.append(" ".join("".join(el.itertext()).split()).casefold())
        if not kinds or any(k not in _ALLOWED_KINDS for k in kinds):
            raise ReadOnlyViolation("audit mode only sends Export requests to TallyPrime; this request was refused")

    def send(self, xml: str) -> str:
        self._check(xml)
        return self._client.send(xml)

    def is_running(self) -> bool:
        return self._client.is_running()

    def loaded_companies(self) -> dict[str, str]:
        return self._client.loaded_companies()


class ReadOnlyQuickBooks:
    """QuickBooks Online, reads only: GET requests, and only these methods."""

    def __init__(self, client: QuickBooksClient):
        self._client = client

    def call(self, method: str, path: str, params: dict | None = None) -> dict:
        if str(method).upper() != "GET":
            raise ReadOnlyViolation(f"audit mode only reads from QuickBooks; a {method} request was refused")
        return self._client._call("GET", path, params=params)

    def report(self, name: str, params: dict | None = None) -> dict:
        return self.call("GET", f"reports/{name}", params)

    def query(self, entity: str, where: str = "") -> list[dict]:
        if not re.fullmatch(r"[A-Za-z]+", entity or ""):
            raise ReadOnlyViolation("not an entity name")
        return self._client.query(entity, where)

    def company_info(self) -> dict:
        return self.call("GET", f"companyinfo/{self._client.realm_id}").get("CompanyInfo", {})

    def preferences(self) -> dict:
        return self.call("GET", "preferences").get("Preferences", {})

    def accounts(self) -> list[dict]:
        return self._client.accounts()
