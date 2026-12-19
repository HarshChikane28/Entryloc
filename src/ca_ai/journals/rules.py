"""The 18 journal tests, JT01 to JT18. Pure code: the same books and the same parameters always give the same results.

Population (common rule): the journals in the period, leaving out cancelled and optional vouchers (JT18 keeps them),
and only those that carry the field a test needs. Exceptions are sorted by (posting date, journal key).
"""
from __future__ import annotations

import re
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation

from .model import ZERO, Dataset, Journal, JournalFileError, population
from .presets import preset

RULES_VERSION = "jt-2"
MAX_SPARSE = 1000


# ---- the catalogue ----------------------------------------------------------------------------------------------
@dataclass(frozen=True)
class ParamSpec:
    name: str
    type: str            # int | amount | share | weekdays | dates | words | choice
    default: object
    description: str
    minimum: float | None = None
    maximum: float | None = None
    choices: tuple = ()


@dataclass(frozen=True)
class TestDef:
    id: str
    name: str
    definition: str
    needs: tuple
    params: tuple = ()
    population: str = "Journals in the period, without cancelled and optional vouchers."


BASIS = ParamSpec("date_basis", "choice", "auto",
                  "Which date to test: auto uses the date entered when the books record it, else the posting date.",
                  choices=("auto", "entry", "posting"))
TESTS: tuple[TestDef, ...] = (
    TestDef("JT01", "Unbalanced journals", "Total debits are not equal to total credits (exact to 0.00).", ()),
    TestDef("JT02", "Weekend entries", "The journal's basis date falls on a weekend day.", (),
            (ParamSpec("weekend_days", "weekdays", [6, 7], "Weekend days, 1 = Monday ... 7 = Sunday.", 1, 7), BASIS)),
    TestDef("JT03", "Holiday entries", "The journal's basis date is one of the listed holidays.", (),
            (ParamSpec("holidays", "dates", [], "Holiday dates (YYYY-MM-DD). Leave empty and the test needs this list."),
             BASIS)),
    TestDef("JT04", "Round amounts", "The journal's value is at least the minimum and an exact multiple of the round unit.",
            (), (ParamSpec("round_unit", "amount", "1000", "A value that is a multiple of this is round.", 0.01),
                 ParamSpec("round_min", "amount", "1000", "Values below this are never called round.", 0))),
    TestDef("JT05", "Near period end", "Posted in the last N calendar days of the period (the last day counts).", (),
            (ParamSpec("period_end_days", "int", 5, "N: how many days before the period end.", 0, 3660),)),
    TestDef("JT06", "Entered after period end", "Posted in the period but entered after the period end.", ("entry_date",),
            population="Journals that have an entry date."),
    TestDef("JT07", "Entered long after posting date", "Entered more than N days after its posting date.", ("entry_date",),
            (ParamSpec("entry_lag_days", "int", 30, "N: days between posting and entry.", 0, 3660),),
            "Journals that have an entry date."),
    TestDef("JT08", "Document date far from posting date",
            "The document (invoice) date and the posting date are more than N days apart.", ("document_date",),
            (ParamSpec("doc_lag_days", "int", 60, "N: days between document date and posting date.", 0, 3660),),
            "Journals that have a document date."),
    TestDef("JT09", "Unusual users",
            "Entered by a user who is rare in this population (under a share and at most a number of entries) or who is "
            "not in the expected list; entries with no user name are included.", ("users",),
            (ParamSpec("rare_user_share", "share", 0.02, "A user with less than this share of the entries is rare.", 0, 1),
             ParamSpec("rare_user_max", "int", 10, "...and at most this many entries.", 0, 10_000_000),
             ParamSpec("expected_users", "words", [], "If filled in, anyone not on this list is unusual.")),
            "Journals that have a user name (blank names are flagged when almost every journal has one)."),
    TestDef("JT10", "Manual entries to revenue", "A manual journal with a line on a revenue account.",
            ("manual_flag", "account_classes"), (), "Manual journals."),
    TestDef("JT11", "Manual entries to cash or bank", "A manual journal with a line on a cash or bank account.",
            ("manual_flag", "account_classes"), (), "Manual journals."),
    TestDef("JT12", "Rarely used accounts", "A line on an account that has only 1 to N lines in the whole population.", (),
            (ParamSpec("rare_account_max", "int", 3, "N: the most lines a rarely used account has.", 0, 10_000_000),)),
    TestDef("JT13", "Possible duplicates",
            "Journals with the same value and the same lines (account, side, amount) within N days, or the same type and "
            "document reference.", (),
            (ParamSpec("dup_days", "int", 0, "N: how many days apart still counts as the same date (0 = same day).", 0, 3660),)),
    TestDef("JT14", "Missing or short descriptions", "The narration and every line description are shorter than N characters.",
            (), (ParamSpec("min_desc_len", "int", 4, "N: the shortest acceptable description.", 0, 1000),)),
    TestDef("JT15", "Suspense and clearing accounts", "A line on a suspense-class account or one whose name has a listed word.",
            (), (ParamSpec("suspense_words", "words", ["suspense", "clearing", "ask my accountant"],
                           "Words that mark a suspense or clearing account."),)),
    TestDef("JT16", "Numbering gaps and repeats",
            "Within each voucher type and number prefix, numbers missing between the lowest and highest, and numbers used "
            "more than once.", (),
            (ParamSpec("numbering_min_group", "int", 3, "Only series with at least this many numbers are tested.", 2, 10_000_000),),
            "Journals with a number that ends in digits."),
    TestDef("JT17", "Large amounts", "The journal's value is at least the threshold.", (),
            (ParamSpec("large_amount", "amount", None, "Your performance materiality or another threshold. Required.", 0),)),
    TestDef("JT18", "Cancelled, optional or post-dated vouchers", "Vouchers carrying a cancelled, optional or post-dated flag. "
            "Informational.", ("voucher_flags",), (), "All vouchers, including flagged ones."),
)
BY_ID = {t.id: t for t in TESTS}
ALL_PARAMS: dict[str, ParamSpec] = {}
for _t in TESTS:
    for _p in _t.params:
        ALL_PARAMS.setdefault(_p.name, _p)

NEED_TEXT = {"entry_date": "records no entry dates", "users": "records no user names",
             "document_date": "records no document dates", "manual_flag": "doesn't say which entries are manual",
             "voucher_flags": "has no cancelled, optional or post-dated flags", "account_classes": "has no account classes"}
FIELD_NAME = {"entry_date": "an entry date", "users": "a user name", "document_date": "a document date",
              "manual_flag": "a manual flag"}


def catalogue() -> list[dict]:
    return [{"id": t.id, "name": t.name, "definition": t.definition, "needs": list(t.needs), "population": t.population,
             "parameters": [{"name": p.name, "type": p.type, "default": p.default, "description": p.description,
                             "minimum": p.minimum, "maximum": p.maximum, "choices": list(p.choices)} for p in t.params],
             "rules_version": RULES_VERSION} for t in TESTS]


def default_params(jurisdiction: str, start: date | None = None, end: date | None = None) -> dict:
    pre = preset(jurisdiction, start, end)
    out = {n: (list(p.default) if isinstance(p.default, list) else p.default) for n, p in ALL_PARAMS.items()}
    out["weekend_days"] = pre["weekend_days"]
    out["holidays"] = pre["holidays"]
    return out


_ASCII_INT = re.compile(r"-?[0-9]{1,15}")
MAX_PARAM_AMOUNT = Decimal(10) ** 18


def _bad(name: str, why: str):
    raise JournalFileError(f"parameter {name}: {why}")


def validate_params(raw: dict, base: dict) -> dict:
    """base (defaults, or the run's current values) overlaid with the user's changes, each checked against the catalogue."""
    if not isinstance(raw, dict):
        raise JournalFileError("parameters must be an object of name: value")
    out = dict(base)
    for name, value in raw.items():
        spec = ALL_PARAMS.get(name)
        if spec is None:
            raise JournalFileError(f"unknown parameter {name!r}")
        out[name] = _clean(spec, value)
    return out


def _clean(spec: ParamSpec, value):
    n = spec.name
    if spec.type == "int":
        if isinstance(value, bool) or not isinstance(value, (int, str)) or (
                isinstance(value, str) and not _ASCII_INT.fullmatch(value.strip())) or len(str(value).strip()) > 15:
            _bad(n, "must be a whole number")
        v = int(value)
        if v < spec.minimum or v > spec.maximum:
            _bad(n, f"must be between {int(spec.minimum)} and {int(spec.maximum)}")
        return v
    if spec.type == "amount":
        if value is None or (isinstance(value, str) and not value.strip()):
            if spec.default is None:
                return None  # clearing an optional threshold
            _bad(n, "an amount is needed")
        if isinstance(value, bool):
            _bad(n, "must be an amount")
        text = str(value).replace(",", "").strip()
        if len(text) > 40:
            _bad(n, "must be an amount")
        try:
            d = Decimal(text)
        except InvalidOperation:
            _bad(n, "must be an amount")
        if not d.is_finite() or d < Decimal(str(spec.minimum)):
            _bad(n, f"must be {spec.minimum} or more")
        if d >= MAX_PARAM_AMOUNT or (d != 0 and d < Decimal("1e-9")):
            _bad(n, "is outside the range Entryloc can use")
        return format(d, "f")
    if spec.type == "share":
        if isinstance(value, bool) or not isinstance(value, (int, float, str)):
            _bad(n, "must be a number between 0 and 1")
        try:
            v = float(value)
        except ValueError:
            _bad(n, "must be a number between 0 and 1")
        if not (0 <= v <= 1):
            _bad(n, "must be between 0 and 1")
        return v
    if spec.type == "weekdays":
        if not isinstance(value, list) or any(isinstance(x, bool) or not isinstance(x, int) or not 1 <= x <= 7 for x in value):
            _bad(n, "must be a list of weekday numbers from 1 (Monday) to 7 (Sunday)")
        return sorted(set(value))
    if spec.type == "dates":
        if not isinstance(value, list):
            _bad(n, "must be a list of dates (YYYY-MM-DD)")
        days = []
        for x in value:
            try:
                days.append(date.fromisoformat(str(x).strip()).isoformat())
            except ValueError:
                _bad(n, f"{x!r} isn't a date (use YYYY-MM-DD)")
        return sorted(set(days))
    if spec.type == "words":
        if not isinstance(value, list) or len(value) > 500 or any(not isinstance(x, str) or len(x) > 200 for x in value):
            _bad(n, "must be a list of up to 500 short texts")
        return [x.strip() for x in value if x.strip()]
    if spec.type == "choice":
        if value not in spec.choices:
            _bad(n, f"must be one of {', '.join(spec.choices)}")
        return value
    raise AssertionError(spec.type)


# ---- results ----------------------------------------------------------------------------------------------------
@dataclass
class ExceptionRec:
    test_id: str
    journal_key: str | None
    subject: str
    facts: dict
    value: Decimal = ZERO


@dataclass
class TestResult:
    id: str
    name: str
    status: str                      # run | not_applicable | needs_parameter
    reason: str = ""
    basis: str = ""
    population_count: int = 0
    population_value: Decimal = ZERO
    exceptions: list[ExceptionRec] = field(default_factory=list)
    params: dict = field(default_factory=dict)

    @property
    def exception_count(self) -> int:
        return len(self.exceptions)

    @property
    def exception_value(self) -> Decimal:
        seen: dict[str, Decimal] = {}
        for e in self.exceptions:
            if e.journal_key is not None:
                seen[e.journal_key] = e.value
        return sum(seen.values(), ZERO)


def money(x: Decimal) -> str:
    return f"{x:.2f}"


class _Ctx:
    def __init__(self, ds: Dataset, params: dict):
        self.ds = ds
        self.p = params
        self.pop = population(ds.journals)
        self.by_key = {j.key: j for j in ds.journals}
        entry = ds.capabilities.get("entry_date", "no")
        basis = params.get("date_basis", "auto")
        # Forcing the entry date on books that record none falls back to the posting date, and the basis says so.
        self.use_entry = (basis == "entry" and entry != "no") or (basis == "auto" and entry == "yes")
        self.basis_label = "entry date" if self.use_entry else "posting date"

    def label(self, key: str) -> str:
        a = self.ds.accounts.get(key)
        if a is None:
            return key
        return f"{a.code} {a.name}".strip() if a.code and a.code != a.name else a.name

    def cls(self, key: str) -> str:
        a = self.ds.accounts.get(key)
        return a.cls if a else "other"

    def basis_date(self, j: Journal) -> date:
        return (j.entry_date or j.posting_date) if self.use_entry else j.posting_date


def _sorted(js):
    return sorted(js, key=lambda j: (j.posting_date, j.key))


def _result(t: TestDef, pop: list[Journal], exceptions: list[ExceptionRec], params: dict, basis: str = "",
            note: str = "") -> TestResult:
    return TestResult(t.id, t.name, "run", note, basis, len(pop), sum((j.value for j in pop), ZERO), exceptions,
                      {k: params.get(k) for k in (p.name for p in t.params)})


def _rec(t: TestDef, j: Journal, facts: dict) -> ExceptionRec:
    return ExceptionRec(t.id, j.key, j.number or j.key, {k: str(v) for k, v in facts.items()}, j.value)


def _have(cap: str, j: Journal) -> bool:
    return {"entry_date": j.entry_date is not None, "users": bool(j.entered_by),
            "document_date": j.document_date is not None, "manual_flag": j.manual is not None}.get(cap, True)


def run_tests(ds: Dataset, params: dict) -> list[TestResult]:
    ctx = _Ctx(ds, params)
    out: list[TestResult] = []
    for t in TESTS:
        out.append(_run_one(t, ctx))
    return out


def _run_one(t: TestDef, ctx: _Ctx) -> TestResult:
    params = ctx.p
    caps = ctx.ds.capabilities
    for need in t.needs:
        if caps.get(need, "no") == "no":
            return TestResult(t.id, t.name, "not_applicable", f"the source {NEED_TEXT.get(need, 'lacks ' + need)}",
                              params={k: params.get(k) for k in (p.name for p in t.params)})
    if t.id == "JT03" and not params.get("holidays"):
        return TestResult(t.id, t.name, "needs_parameter", "no holiday dates were given: fill in the holidays list",
                          ctx.basis_label, params={k: params.get(k) for k in ("holidays", "date_basis")})
    if t.id == "JT17" and params.get("large_amount") in (None, ""):
        return TestResult(t.id, t.name, "needs_parameter", "set the large-amount threshold (for example your performance "
                          "materiality)", params={"large_amount": None})
    pop = ctx.pop if t.id != "JT18" else list(ctx.ds.journals)
    note = ""
    # journals that lack a field a test needs aren't tested; say how many
    if t.id == "JT10" or t.id == "JT11":
        pop = [j for j in pop if j.manual is True]
    else:
        for need in t.needs:
            if need in FIELD_NAME:
                if need == "users" and caps.get(need) == "yes":
                    continue  # blank names are findings, not gaps
                with_field = [j for j in pop if _have(need, j)]
                if len(with_field) != len(pop):
                    note = f"{len(pop) - len(with_field)} journals without {FIELD_NAME[need]} not tested"
                    pop = with_field
    fn = _FUNCS[t.id]
    res = fn(t, ctx, pop)
    if note:
        res.reason = (res.reason + "; " if res.reason else "") + note
    return res


# ---- the tests --------------------------------------------------------------------------------------------------
def _jt01(t, ctx, pop):
    ex = [_rec(t, j, {"debits": money(j.value), "credits": money(j.credits), "difference": money(j.value - j.credits)})
          for j in _sorted(pop) if not j.balanced]
    return _result(t, pop, ex, ctx.p)


def _jt02(t, ctx, pop):
    wk = set(ctx.p["weekend_days"])
    names = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]
    ex = []
    for j in _sorted(pop):
        d = ctx.basis_date(j)
        if d.isoweekday() in wk:
            ex.append(_rec(t, j, {"basis_date": d.isoformat(), "weekday": names[d.weekday()], "basis": ctx.basis_label}))
    return _result(t, pop, ex, ctx.p, ctx.basis_label)


def _jt03(t, ctx, pop):
    hol = set(ctx.p["holidays"])
    ex = []
    for j in _sorted(pop):
        d = ctx.basis_date(j)
        if d.isoformat() in hol:
            ex.append(_rec(t, j, {"basis_date": d.isoformat(), "basis": ctx.basis_label}))
    return _result(t, pop, ex, ctx.p, ctx.basis_label)


def _jt04(t, ctx, pop):
    unit, floor = Decimal(ctx.p["round_unit"]), Decimal(ctx.p["round_min"])
    ex = []
    for j in _sorted(pop):
        v = j.value
        if v > 0 and v >= floor and v % unit == 0:
            ex.append(_rec(t, j, {"value": money(v), "round_unit": ctx.p["round_unit"]}))
    return _result(t, pop, ex, ctx.p)


def _jt05(t, ctx, pop):
    end = ctx.ds.period_end
    cutoff = end - timedelta(days=ctx.p["period_end_days"])
    ex = [_rec(t, j, {"posting_date": j.posting_date.isoformat(), "days_before_period_end": (end - j.posting_date).days})
          for j in _sorted(pop) if j.posting_date > cutoff]
    return _result(t, pop, ex, ctx.p, "posting date")


def _jt06(t, ctx, pop):
    end = ctx.ds.period_end
    ex = [_rec(t, j, {"entry_date": j.entry_date.isoformat(), "posting_date": j.posting_date.isoformat(),
                      "period_end": end.isoformat()}) for j in _sorted(pop) if j.entry_date > end]
    return _result(t, pop, ex, ctx.p, "entry date")


def _jt07(t, ctx, pop):
    lag = ctx.p["entry_lag_days"]
    ex = [_rec(t, j, {"entry_date": j.entry_date.isoformat(), "posting_date": j.posting_date.isoformat(),
                      "days_after_posting": (j.entry_date - j.posting_date).days})
          for j in _sorted(pop) if (j.entry_date - j.posting_date).days > lag]
    return _result(t, pop, ex, ctx.p, "entry date")


def _jt08(t, ctx, pop):
    lag = ctx.p["doc_lag_days"]
    ex = [_rec(t, j, {"document_date": j.document_date.isoformat(), "posting_date": j.posting_date.isoformat(),
                      "days_apart": abs((j.posting_date - j.document_date).days)})
          for j in _sorted(pop) if abs((j.posting_date - j.document_date).days) > lag]
    return _result(t, pop, ex, ctx.p, "posting date")


def _user_key(name: str) -> str:
    return " ".join(name.split()).casefold()


def _jt09(t, ctx, pop):
    n = len(pop)
    named = [j for j in pop if (j.entered_by or "").strip()]
    counts = Counter(_user_key(j.entered_by) for j in named)
    shown: dict[str, Counter] = defaultdict(Counter)
    for j in named:
        shown[_user_key(j.entered_by)][" ".join(j.entered_by.split())] += 1
    expected = {_user_key(u) for u in ctx.p["expected_users"]}
    share_limit = Decimal(str(ctx.p["rare_user_share"]))
    unusual: dict[str, str] = {}
    for u, c in counts.items():
        share = Decimal(c) / Decimal(n) if n else Decimal(0)
        if share < share_limit and c <= ctx.p["rare_user_max"]:
            unusual[u] = "rare user"
        elif expected and u not in expected:
            unusual[u] = "not in the expected users list"
    ex = []
    for j in _sorted(pop):
        if not (j.entered_by or "").strip():
            ex.append(_rec(t, j, {"user": "(blank)", "reason": "no user name on the entry"}))
            continue
        u = _user_key(j.entered_by)
        if u in unusual:
            share = Decimal(counts[u]) / Decimal(n)
            ex.append(_rec(t, j, {"user": shown[u].most_common(1)[0][0], "entries_by_user": counts[u],
                                  "share": f"{share:.4f}", "reason": unusual[u]}))
    return _result(t, pop, ex, ctx.p)


def _manual_to(t, ctx, pop, cls: str, label: str):
    ex = []
    for j in _sorted(pop):
        hit = sorted({ctx.label(ln.account) for ln in j.lines if ctx.cls(ln.account) == cls})
        if hit:
            ex.append(_rec(t, j, {label: "; ".join(hit)}))
    return _result(t, pop, ex, ctx.p)


def _jt10(t, ctx, pop):
    return _manual_to(t, ctx, pop, "revenue", "revenue_accounts")


def _jt11(t, ctx, pop):
    return _manual_to(t, ctx, pop, "cash", "cash_accounts")


def _jt12(t, ctx, pop):
    cap = ctx.p["rare_account_max"]
    lines: Counter = Counter()
    for j in pop:
        for ln in j.lines:
            lines[ln.account] += 1
    rare = {a for a, c in lines.items() if 1 <= c <= cap}
    ex = []
    for j in _sorted(pop):
        hit = sorted({a for a in (ln.account for ln in j.lines) if a in rare})
        if hit:
            ex.append(_rec(t, j, {"accounts": "; ".join(f"{ctx.label(a)} ({lines[a]} line{'s' if lines[a] != 1 else ''})"
                                                       for a in hit)}))
    return _result(t, pop, ex, ctx.p)


_NON_ALNUM = re.compile(r"[^A-Z0-9]")
MAX_OTHERS = 5


def _jt13(t, ctx, pop):
    js = _sorted(pop)
    parent = list(range(len(js)))

    def find(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    def union(a, b):
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[max(ra, rb)] = min(ra, rb)

    why: dict[int, set] = defaultdict(set)
    sig: dict[tuple, list[int]] = defaultdict(list)
    for i, j in enumerate(js):
        if not j.lines:
            continue
        key = (j.value, tuple(sorted((ln.account, "D" if ln.debit > 0 else "C", ln.debit if ln.debit > 0 else ln.credit)
                                     for ln in j.lines)))
        sig[key].append(i)
    gap = ctx.p["dup_days"]
    for members in sig.values():
        if len(members) < 2:
            continue
        members.sort(key=lambda i: js[i].posting_date)
        for a, b in zip(members, members[1:]):
            if (js[b].posting_date - js[a].posting_date).days <= gap:
                union(a, b)
                why[a].add("same value and lines")
                why[b].add("same value and lines")
    refs: dict[tuple, list[int]] = defaultdict(list)
    for i, j in enumerate(js):
        r = _NON_ALNUM.sub("", (j.document_ref or "").upper())
        if r:
            refs[(j.base_type, r)].append(i)
    for members in refs.values():
        for a, b in zip(members, members[1:]):
            union(a, b)
            why[a].add("same document reference")
            why[b].add("same document reference")
    groups: dict[int, list[int]] = defaultdict(list)
    for i in range(len(js)):
        groups[find(i)].append(i)
    ex = []
    n = 0
    for root in sorted(groups):
        members = groups[root]
        if len(members) < 2:
            continue
        n += 1
        reasons = sorted(set().union(*(why[i] for i in members)))
        names = [js[o].number or js[o].key for o in members]
        for k, i in enumerate(members):
            # The first few other members, then a count: a big group must not repeat every number in every member.
            first = [x for pos, x in enumerate(names[:MAX_OTHERS + 1]) if pos != k][:MAX_OTHERS]
            more = len(members) - 1 - len(first)
            others = ", ".join(first) + (f" and {more} more" if more > 0 else "")
            ex.append(_rec(t, js[i], {"group": n, "matched_on": " and ".join(reasons), "others": others}))
    ex.sort(key=lambda e: (ctx.by_key[e.journal_key].posting_date, e.journal_key))
    return _result(t, pop, ex, ctx.p)


def _jt14(t, ctx, pop):
    m = ctx.p["min_desc_len"]
    ex = []
    for j in _sorted(pop):
        if len(j.narration.strip()) < m and all(len(ln.description.strip()) < m for ln in j.lines):
            ex.append(_rec(t, j, {"narration": j.narration.strip()[:100], "minimum_length": m}))
    return _result(t, pop, ex, ctx.p)


def _jt15(t, ctx, pop):
    words = [w.casefold() for w in ctx.p["suspense_words"] if w.strip()]
    ex = []
    for j in _sorted(pop):
        hit = set()
        for ln in j.lines:
            a = ctx.ds.accounts.get(ln.account)
            name = (a.name if a else ln.account).casefold()
            if ctx.cls(ln.account) == "suspense" or any(w in name for w in words):
                hit.add(ctx.label(ln.account))
        if hit:
            ex.append(_rec(t, j, {"accounts": "; ".join(sorted(hit))}))
    return _result(t, pop, ex, ctx.p)


_NUMBER = re.compile(r"^(.*?)(\d+)$")


def _jt16(t, ctx, pop):
    minimum = ctx.p["numbering_min_group"]
    parsed: dict[tuple, list[tuple[int, int, Journal]]] = defaultdict(list)
    in_pop = {j.key for j in pop}
    for j in ctx.ds.journals:  # cancelled vouchers keep their numbers, so they count as used
        m = _NUMBER.match((j.number or "").strip()[-200:])
        if not m or len(m.group(2)) > 15:  # a run of digits that long is an id, not a document number
            continue
        parsed[(j.jtype, m.group(1))].append((int(m.group(2)), len(m.group(2)), j))
    pop_js = [j for g in parsed.values() for _, _, j in g if j.key in in_pop]
    ex: list[ExceptionRec] = []
    for (jtype, prefix), items in sorted(parsed.items()):
        if len(items) < minimum:
            continue
        label = f"{jtype} {prefix}".strip() or "(no prefix)"
        used = Counter(n for n, _, _ in items)
        widths = Counter(w for _, w, _ in items).most_common()
        width = max(w for w, c in widths if c == widths[0][1])
        lo, hi = min(used), max(used)
        missing = (hi - lo + 1) - len(used)
        fmt = lambda n: f"{prefix}{str(n).zfill(width)}"  # noqa: E731
        if missing > MAX_SPARSE:
            ex.append(ExceptionRec(t.id, None, f"numbering is sparse: {missing} missing", {"series": label, "missing": str(missing)}))
        elif missing:
            start = None
            for n in range(lo, hi + 2):
                gone = n <= hi and n not in used
                if gone and start is None:
                    start = n
                if not gone and start is not None:
                    end = n - 1
                    count = end - start + 1
                    subject = f"{fmt(start)} missing" if count == 1 else f"{fmt(start)} to {fmt(end)} missing ({count})"
                    ex.append(ExceptionRec(t.id, None, subject,
                                           {"series": label, "from": fmt(start), "to": fmt(end), "missing": str(count)}))
                    start = None
        for n, c in sorted(used.items()):
            if c > 1:
                for _, _, j in sorted((x for x in items if x[0] == n), key=lambda x: (x[2].posting_date, x[2].key)):
                    ex.append(ExceptionRec(t.id, j.key, j.number, {"series": label, "number": fmt(n), "used_times": str(c)}, j.value))
    ex.sort(key=lambda e: (e.journal_key is not None, e.subject if e.journal_key is None else "",
                           ctx.by_key[e.journal_key].posting_date if e.journal_key else date.min,
                           e.journal_key or ""))
    return TestResult(t.id, t.name, "run", "", "", len(pop_js), sum((j.value for j in pop_js), ZERO), ex,
                      {"numbering_min_group": minimum})


def _jt17(t, ctx, pop):
    limit = Decimal(ctx.p["large_amount"])
    ex = [_rec(t, j, {"value": money(j.value), "threshold": ctx.p["large_amount"]}) for j in _sorted(pop) if j.value >= limit]
    return _result(t, pop, ex, ctx.p)


def _jt18(t, ctx, pop):
    ex = [_rec(t, j, {"flags": ", ".join(sorted(j.flags))}) for j in _sorted(pop) if j.flags]
    return _result(t, pop, ex, ctx.p)


_FUNCS = {f"JT{n:02d}": globals()[f"_jt{n:02d}"] for n in range(1, 19)}
