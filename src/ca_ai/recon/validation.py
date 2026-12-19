"""Check a sample reconciliation against the answers known in advance (expected_results.json, written by
scripts/make_recon_samples.py from its own case list, not by running the matcher)."""
from __future__ import annotations

import json
from pathlib import Path

SAMPLE_DIR = Path(__file__).resolve().parents[1] / "samples" / "reconciliation"


def expected_results() -> dict:
    return json.loads((SAMPLE_DIR / "expected_results.json").read_text(encoding="utf-8"))


def _item(what: str, expected, actual) -> dict:
    return {"what": what, "expected": expected, "actual": actual, "ok": expected == actual}


def check_run(run: dict, rows: list[dict]) -> dict:
    exp = expected_results()
    items: list[dict] = []
    if run["kind"] == "gst_2b":
        e = exp["india"]
        counts = {b: sum(1 for r in rows if r["bucket"] == b) for b in e["counts"]}
        items.append(_item("Documents per group", e["counts"], counts))
        items.append(_item("Input tax credit at risk", e["itc_at_risk"], run["summary"].get("itc_at_risk")))
        items.append(_item("Client GSTIN read from GSTR-2B", e["client_gstin"], run["summary"].get("client_gstin")))
        by = {}
        for r in rows:
            d = r["books"] or r["other"]
            by.setdefault((d["number"], r["bucket"]), set()).update(r["flags"])
        for c in e["items"]:
            number = c["books"] or c["gstr2b"]
            got = by.get((number, c["bucket"]))
            items.append(_item(f"{c['case']} {number} is {c['bucket']}", True, got is not None))
            if got is not None:
                for f in c["flags"]:
                    items.append(_item(f"{c['case']} has flag {f}", True, f in got))
    else:
        e = exp["uk"]
        boxes = {str(r["books"]["box"]): r["books"] for r in rows if r["bucket"] == "BOX"}
        for n, want in e["boxes"].items():
            got = boxes.get(n, {})
            for k, v in want.items():
                items.append(_item(f"Box {n} {k}", v, got.get(k)))
        items.append(_item("Return arithmetic ok", e["arithmetic_ok"], run["summary"].get("arithmetic_ok")))
        items.append(_item("VAT settlements excluded", e["settlements"],
                           sorted(r["books"]["number"] for r in rows if r["bucket"] == "SETTLEMENT")))
        items.append(_item("Journals with no VAT", e["no_vat"], sorted(r["books"]["number"] for r in rows if r["bucket"] == "NO_VAT")))
        items.append(_item("Unclassified journals", e["unclassified"],
                           sorted(r["books"]["number"] for r in rows if r["bucket"] == "UNCLASSIFIED")))
    ok = all(i["ok"] for i in items)
    return {"items": items, "passed": ok, "matched": sum(1 for i in items if i["ok"]), "total": len(items)}
