"""The calculate tool: exact decimal arithmetic, so the model never does sums in its head.

In the 2026-11-05 test both models got a 12-amount sum wrong on their own and right with this tool.
"""
from __future__ import annotations

import ast
import operator
import re
from decimal import ROUND_HALF_UP, Decimal, DivisionByZero, InvalidOperation, localcontext

from .money import PAISA

MAX_LENGTH = 1000
_BINARY = {ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul, ast.Div: operator.truediv}
_UNARY = {ast.UAdd: operator.pos, ast.USub: operator.neg}


class CalcError(ValueError):
    """The expression isn't plain arithmetic."""


def _clean(expression: str) -> str:
    text = (expression or "").strip()
    if len(text) > MAX_LENGTH:
        raise CalcError(f"expression is longer than {MAX_LENGTH} characters")
    text = re.sub(r"(?i)₹|\brs\.?|\binr\b", "", text)
    text = text.replace(",", "").replace("×", "*").replace("÷", "/")
    return re.sub(r"(\d+(?:\.\d+)?)\s*%", r"(\1/100)", text)


def evaluate(expression: str) -> Decimal:
    """Evaluate numbers, + - * / and brackets exactly. Indian digit grouping and ₹/Rs are allowed; % means /100."""
    text = _clean(expression)
    if not text:
        raise CalcError("empty expression")
    try:
        tree = ast.parse(text, mode="eval")
    except SyntaxError:
        raise CalcError(f"can't read {expression!r} as arithmetic") from None

    def ev(node: ast.AST) -> Decimal:
        if isinstance(node, ast.Constant) and type(node.value) in (int, float):
            return Decimal(ast.get_source_segment(text, node) or str(node.value))  # exact digits, not a float
        if isinstance(node, ast.BinOp) and type(node.op) in _BINARY:
            return _BINARY[type(node.op)](ev(node.left), ev(node.right))
        if isinstance(node, ast.UnaryOp) and type(node.op) in _UNARY:
            return _UNARY[type(node.op)](ev(node.operand))
        raise CalcError(f"only numbers, + - * / and brackets are allowed (found {type(node).__name__})")

    with localcontext() as ctx:
        ctx.prec = 34
        try:
            return ev(tree.body)
        except (DivisionByZero, ZeroDivisionError):
            raise CalcError("division by zero") from None
        except InvalidOperation:
            raise CalcError("invalid arithmetic") from None


def calculate(expression: str) -> dict:
    """Tool output: the result rounded to the paisa, plus the exact value."""
    value = evaluate(expression)
    with localcontext() as ctx:
        ctx.prec = 60
        return {"result": str(value.quantize(PAISA, rounding=ROUND_HALF_UP)), "exact": format(value.normalize(), "f")}
