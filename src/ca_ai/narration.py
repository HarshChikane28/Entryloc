"""The pattern of a bank narration, used as the key of a learned rule.

Numbers and month names change from one statement to the next for the same kind of payment, so both become '#':
'UPI-MSEDCL-ELECTRICITY BILL OCT' and 'UPI-MSEDCL-ELECTRICITY BILL JAN' share the key 'UPI MSEDCL ELECTRICITY BILL #'.
"""
from __future__ import annotations

import re

_MONTH = re.compile(r"#?(JAN(UARY)?|FEB(RUARY)?|MAR(CH)?|APR(IL)?|MAY|JUNE?|JULY?|AUG(UST)?|SEPT?(EMBER)?"
                    r"|OCT(OBER)?|NOV(EMBER)?|DEC(EMBER)?)#?")


def narration_key(narration: str) -> str:
    """'NEFT-SHAH METALS-INV 2231' and 'NEFT-SHAH METALS-INV 0457' share the key 'NEFT SHAH METALS INV #'.
    A whole word that is a month name (alone or joined to a number, as in OCT24) also becomes '#'.
    Applying it to a key gives the same key, so stored keys can be worked out again."""
    text = re.sub(r"[0-9]+", "#", narration.upper())
    text = re.sub(r"[^A-Z#]+", " ", text)
    text = " ".join("#" if _MONTH.fullmatch(word) else word for word in text.split())
    text = re.sub(r"#(\s*#)+", "#", text)
    return " ".join(text.split())
