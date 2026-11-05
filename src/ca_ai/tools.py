"""Built-in tools for the agent. Each one does exact work in code; the model only decides when to call it."""
from __future__ import annotations

from typing import Sequence, Union

from pydantic import BaseModel, Field

from .agent import Tool
from .calculator import calculate
from .gst import check_gstin, split_inclusive, tax_on
from .ledgers import Ledger

Number = Union[str, int, float]  # models send numbers either way


class CalculateArgs(BaseModel):
    expression: str = Field(description="Plain arithmetic with numbers, + - * / and brackets, e.g. 118000/1.18")


class SplitArgs(BaseModel):
    total: Number = Field(description="Invoice total including GST, e.g. 118000")
    rate: Number = Field(description="GST rate in percent, e.g. 18")


class TaxArgs(BaseModel):
    taxable_value: Number = Field(description="Taxable value before GST, e.g. 75250")
    rate: Number = Field(description="GST rate in percent, e.g. 18")
    intra_state: bool = Field(description="true if the supplier and the place of supply are in the same state "
                                          "(CGST + SGST); false between states (IGST)")


class GstinArgs(BaseModel):
    gstin: str = Field(description="The 15-character GSTIN to check")


class FindLedgerArgs(BaseModel):
    query: str = Field(description="Part of a ledger name, e.g. 'shah' or 'electricity'")


def _split(args: SplitArgs) -> dict:
    taxable, gst = split_inclusive(args.total, args.rate)
    return {"taxable_value": str(taxable), "gst": str(gst)}


def _tax(args: TaxArgs) -> dict:
    t = tax_on(args.taxable_value, args.rate, args.intra_state)
    return {"cgst": str(t.cgst), "sgst": str(t.sgst), "igst": str(t.igst), "total_tax": str(t.total_tax),
            "invoice_total": str(t.invoice_total)}


def _gstin(args: GstinArgs) -> dict:
    c = check_gstin(args.gstin)
    return {"gstin": c.gstin, "valid": c.valid, "problems": c.problems, "state_code": c.state_code,
            "state": c.state, "pan": c.pan}


def _find_ledger(ledgers: Sequence[Ledger]):
    def find(args: FindLedgerArgs) -> dict:
        words = [w for w in args.query.lower().split() if w]
        scored = []
        for led in ledgers:
            name = led.name.lower()
            hits = sum(w in name for w in words)
            if hits:
                scored.append((hits, -len(led.name), led))
        scored.sort(key=lambda s: (s[0], s[1]), reverse=True)
        return {"matches": [{"name": led.name, "group": led.group} for _, _, led in scored[:5]]}
    return find


def builtin_tools(ledgers: Sequence[Ledger] = ()) -> list[Tool]:
    tools = [
        Tool("calculate", "Evaluate an arithmetic expression exactly. Use it for every money calculation. "
             "Write plain numbers without commas or currency signs.", CalculateArgs, lambda a: calculate(a.expression)),
        Tool("gst_split_inclusive", "Split an amount that includes GST into the taxable value and the GST.", SplitArgs, _split),
        Tool("gst_tax", "Work out CGST, SGST or IGST on a taxable value.", TaxArgs, _tax),
        Tool("validate_gstin", "Check a GSTIN's format, state code and check character.", GstinArgs, _gstin),
    ]
    if ledgers:
        tools.append(Tool("find_ledger", "Search the client's ledger list by part of a ledger name.",
                          FindLedgerArgs, _find_ledger(ledgers), effect="read"))
    return tools
