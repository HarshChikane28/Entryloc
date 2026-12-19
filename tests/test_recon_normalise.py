"""Invoice-number normalisation for GST matching."""
from __future__ import annotations

import pytest

from ca_ai.recon.gst_match import norm_loose, norm_strict


@pytest.mark.parametrize("raw,strict", [("ES/2025-26/0412", "ES2025260412"), ("inv-0001", "INV0001"), (" HM 1187 ", "HM1187"),
                                        ("A\u2013B/12", "AB12"), (None, ""), ("", "")])
def test_strict_keeps_letters_and_digits_only(raw, strict):
    assert norm_strict(raw) == strict


@pytest.mark.parametrize("raw,loose", [
    ("ES/2025-26/0412", "ES412"), ("NL/0098/2025-26", "NL98"), ("NL-98", "NL98"), ("INV-0001", "INV1"), ("FY25-26/77", "77"),
    ("2025-26", ""), ("2019-24", "201924"), ("A000", "A0"), ("0", "0"), ("2025/26-INV9", "INV9")])
def test_loose_drops_financial_year_pair_and_leading_zeros(raw, loose):
    assert norm_loose(raw) == loose


def test_a_number_that_is_only_a_year_never_matches_anything():
    assert norm_loose("2025-26") == "" == norm_loose("")


def test_loose_is_stable():
    assert norm_loose(norm_loose("ES/2025-26/0412")) == norm_loose("ES/2025-26/0412")
