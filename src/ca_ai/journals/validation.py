"""The synthetic validation pack (Northgate Trading Ltd, made up) and the check of a run against its expected results."""
from __future__ import annotations

import json
from datetime import date
from pathlib import Path

from .model import JournalFileError

SAMPLE_DIR = Path(__file__).resolve().parent.parent / "samples" / "journal_testing"
VARIANTS = ("main", "incomplete", "unbalanced")
CLIENT_LABEL = "Northgate Trading Ltd (SYNTHETIC SAMPLE)"
BANNER = "SYNTHETIC SAMPLE DATA: Northgate Trading Ltd is fictitious"


def expected_results() -> dict:
    return json.loads((SAMPLE_DIR / "expected_results.json").read_text(encoding="utf-8"))


def sample_files(variant: str) -> tuple[str, bytes, str, bytes]:
    if variant not in VARIANTS:
        raise JournalFileError(f"variant must be one of {', '.join(VARIANTS)}")
    names = expected_results()["files"][variant]
    return (names["gl"], (SAMPLE_DIR / names["gl"]).read_bytes(), names["tb"], (SAMPLE_DIR / names["tb"]).read_bytes())


def sample_period() -> tuple[date, date]:
    p = expected_results()["period"]
    return date.fromisoformat(p["start"]), date.fromisoformat(p["end"])


def sample_params() -> dict:
    return dict(expected_results()["params"])


def _item(what: str, expected, actual) -> dict:
    return {"what": what, "expected": expected, "actual": actual, "ok": expected == actual}


def check_run(variant: str, completeness: dict, differences: dict[str, str], counts: dict,
              tests: dict[str, dict] | None) -> dict:
    """Compare a run with expected_results.json. `differences` is {account key: diff}; `tests` is
    {test id: {status, population_count, exceptions: [{number, subject, journal_key, facts}]}} or None when not run."""
    exp = expected_results()["variants"][variant]
    items: list[dict] = []
    ec = exp["completeness"]
    items.append(_item("Completeness status", ec["status"], completeness.get("status")))
    items.append(_item("Accounts that don't tie", ec["accounts_differ"], len(differences)))
    items.append(_item("Differences by account", dict(sorted(ec["differences"].items())), dict(sorted(differences.items()))))
    items.append(_item("Unbalanced journals", ec["journals_unbalanced"], completeness.get("journals_unbalanced")))
    for needle in ec.get("reasons_contain", []):
        items.append(_item(f"Completeness reason mentions '{needle}'", True,
                           any(needle in r for r in completeness.get("reasons", []))))
    items.append(_item("Journals loaded", exp["counts"]["journals"], counts.get("journals")))
    items.append(_item("Journals outside the period", exp["counts"]["outside_period"], counts.get("outside_period")))
    items.append(_item("Rows rejected", exp["counts"]["rejected"], counts.get("rejected_rows")))
    if exp.get("tests") is None:
        items.append(_item("Tests are gated until completeness is shown", True, tests is None))
    elif tests is None:
        items.append(_item("Tests were run", True, False))
    else:
        for tid, want in exp["tests"].items():
            got = tests.get(tid)
            if got is None:
                items.append(_item(f"{tid} ran", True, False))
                continue
            items.append(_item(f"{tid} status", want["status"], got["status"]))
            if want["status"] != "run":
                continue
            items.append(_item(f"{tid} population (journals)", want["population"], got["population_count"]))
            if "subjects" in want:
                items.append(_item(f"{tid} findings", want["subjects"], sorted(e["subject"] for e in got["exceptions"])))
            else:
                items.append(_item(f"{tid} exceptions", sorted(want["exceptions"]),
                                   sorted(e["number"] for e in got["exceptions"])))
            if "groups" in want:
                items.append(_item(f"{tid} groups", want["groups"], len({e["facts"].get("group") for e in got["exceptions"]})))
            if "facts" in want and got["exceptions"]:
                items.append(_item(f"{tid} facts", want["facts"],
                                   {k: got["exceptions"][0]["facts"].get(k) for k in want["facts"]}))
    return {"variant": variant, "passed": all(i["ok"] for i in items), "items": items,
            "matched": sum(1 for i in items if i["ok"]), "total": len(items)}
