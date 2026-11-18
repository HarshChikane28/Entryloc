"""Bank statement → Tally, end to end, through the product's own workflow with the real model (2026-11-17).

Statement: the lines of Tally's demo company (Venkateshwara Traders) dated the 1st, 2nd or 31st, built by
demo_statement.py from Tally's own data. Companies: "Entryloc Demo Books" (real books) and "Entryloc Demo Copy" (copy),
both with books from 1-Apr-2020, made by Harsh.

1. The product reads the statement; the model maps each line or proposes a new ledger.
2. A stand-in CA (this script, labelled "CA stand-in (test)") reviews every line against the demo's own answers:
   it confirms what the model got right, corrects what it got wrong, approves right proposals (fixing their group if
   needed) and rejects wrong ones. Every correction is counted: that is how much CA work the model left.
3. The product creates the new ledgers and posts the vouchers to the copy, then, after approval, to the real books.
4. Code reads both companies back from Tally and checks every line: voucher there, right ledger, amount and side.

Usage: python -m ca_ai.bench.demo_e2e --run N
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

KEY = Path(r"D:\ca-ai\testdata\tally-demo\statement")
RUNS = Path(r"D:\ca-ai\runs\demo-e2e")
CA = "CA stand-in (test)"


def norm(text) -> str:
    return " ".join(str(text or "").split()).casefold()


def main(argv: list[str] | None = None) -> int:
    from ..audit import AuditLog
    from ..config import Settings
    from ..llm import OllamaLLM
    from ..service import Service
    from ..store import Store
    from ..tally import TallyClient
    from .tally_lab import TallyLab
    from .tally_run import keep_awake

    ap = argparse.ArgumentParser()
    ap.add_argument("--run", type=int, required=True)
    ap.add_argument("--tally", default="Entryloc Demo Books")
    ap.add_argument("--copy", default="Entryloc Demo Copy")
    ap.add_argument("--bank", default="Bank of Baroda-Savings A/c")
    ap.add_argument("--model", default="ministral-3:8b")
    args = ap.parse_args(argv)
    keep_awake()
    out = RUNS / f"run-{args.run:02d}"
    if (out / "summary.json").exists():
        raise SystemExit(f"{out} already has results")
    out.mkdir(parents=True, exist_ok=True)
    key = json.loads((KEY / "key-educational-dates.json").read_text(encoding="utf-8"))["lines"]
    settings = Settings(data_dir=out / "data")
    tally = TallyClient("http://127.0.0.1:9000", timeout=120)
    svc = Service(settings, Store(settings.db_path), AuditLog(settings.audit_path),
                  OllamaLLM(settings.ollama_url, args.model, timeout=900, seed=42), tally)
    cid = svc.create_company("Entryloc Demo", tally_company=args.tally, shadow_company=args.copy)["id"]
    svc.sync_ledgers_from_tally(cid)
    bid = svc.create_batch(cid, "statement-educational-dates.csv",
                           (KEY / "statement-educational-dates.csv").read_bytes(), bank_ledger=args.bank)["id"]
    print(f"{len(key)} lines; mapping with {args.model}…", flush=True)
    t0 = time.perf_counter()
    view = svc.map_batch(bid)
    map_seconds = round(time.perf_counter() - t0, 1)

    # ---- 1. what the model did, before any CA work
    proposals = {nl["name"]: nl for nl in svc.new_ledgers(cid)}
    model = []
    for ln, want in zip(view["lines"], key):
        prop = proposals.get(ln["ledger"] or "")
        model.append({"line_no": ln["line_no"], "narration": ln["narration"], "expected": want["ledger"],
                      "expected_group": want["group"], "got": ln["ledger"], "proposed": bool(prop),
                      "proposed_group": prop["group"] if prop else None, "reason": ln["reason"],
                      "ledger_ok": norm(ln["ledger"]) == norm(want["ledger"]),
                      "group_ok": prop is not None and norm(prop["group"]) == norm(want["group"])})
    print(f"model: {sum(m['ledger_ok'] for m in model)} of {len(model)} lines on the right ledger "
          f"({map_seconds} s)", flush=True)

    # ---- 2. the stand-in CA reviews every line against the demo's answers
    corrections = {"line_ledger": 0, "proposal_group": 0, "proposal_rejected": 0, "ledger_created_by_ca": 0}
    known = {norm(led["name"]) for led in svc.ledgers(cid)}
    groups_by_ledger = {norm(r["ledger"]): r["group"] for r in key}
    for m, want in zip(model, key):
        open_new = {norm(nl["name"]): nl for nl in svc.new_ledgers(cid) if nl["status"] in ("proposed", "approved")}
        if m["ledger_ok"]:
            svc.review_line(bid, m["line_no"], m["got"], CA)
            continue
        corrections["line_ledger"] += 1
        if norm(want["ledger"]) in known or norm(want["ledger"]) in open_new:
            name = (open_new.get(norm(want["ledger"])) or {}).get("name") or want["ledger"]
            svc.review_line(bid, m["line_no"], name, CA, "corrected to the demo's ledger")
        else:
            svc.line_new_ledger(bid, m["line_no"], want["ledger"], want["group"], {}, CA, "the demo's ledger")
            corrections["ledger_created_by_ca"] += 1
    for nl in svc.new_ledgers(cid, "proposed"):
        want_group = groups_by_ledger.get(norm(nl["name"]))
        if want_group is None:
            svc.reject_new_ledger(nl["id"], CA, "not a ledger the demo uses")
            corrections["proposal_rejected"] += 1
        else:
            if norm(want_group) != norm(nl["group"]):
                corrections["proposal_group"] += 1
            svc.approve_new_ledger(nl["id"], CA, group=want_group)

    # ---- 3. copy first, then the real books
    view = svc.post_shadow(bid, actor=CA)
    shadow = view["shadow_result"]
    print(f"copy: {view['status']}, {shadow.get('created')} vouchers created, ledgers "
          f"{sum(r['ok'] for r in shadow.get('ledgers', []))} ok", flush=True)
    live = None
    if view["status"] == "shadow_posted":
        svc.approve(bid, CA)
        view = svc.post_live(bid, CA, confirm=True)
        live = view["live_result"]
        print(f"real books: {view['status']}, {live.get('created')} vouchers created", flush=True)

    # ---- 4. read both companies back from Tally and check every line
    checks = {}
    for comp in (args.copy, args.tally):
        snap = TallyLab(tally, comp, books_from=tally.books_from(comp), to_date="20991231").snapshot()
        pool = list(snap["vouchers"])
        found = 0
        for want in key:
            amount = want["withdrawal"] or want["deposit"]
            side = "Dr" if want["withdrawal"] else "Cr"  # the other ledger's side
            hit = next((v for v in pool if v["date"] == want["date"] and any(
                norm(e["ledger"]) == norm(want["ledger"]) and e["amount"] == amount and e["drcr"] == side
                for e in v["entries"])), None)
            if hit:
                pool.remove(hit)
                found += 1
        ledgers_ok = sum(1 for led in {r["ledger"]: r["group"] for r in key}.items()
                         if norm(snap["ledgers"].get(norm(led[0]), {}).get("group")) == norm(led[1]))
        checks[comp] = {"lines_found": found, "lines": len(key), "extra_vouchers": len(pool),
                        "ledgers_right_group": ledgers_ok, "ledgers": len({r["ledger"] for r in key})}
    summary = {"run": args.run, "model": args.model, "lines": len(key), "map_seconds": map_seconds,
               "model_lines_right": sum(m["ledger_ok"] for m in model),
               "model_proposals": sum(m["proposed"] for m in model),
               "model_proposal_groups_right": sum(m["group_ok"] for m in model if m["proposed"]),
               "model_asked_ca": sum(m["got"] is None for m in model),
               "ca_corrections": corrections, "copy": shadow, "real_books": live, "read_back": checks}
    (out / "model_lines.jsonl").write_text("\n".join(json.dumps(m, ensure_ascii=False) for m in model) + "\n",
                                           encoding="utf-8")
    (out / "summary.json").write_text(json.dumps(summary, indent=2, ensure_ascii=False, default=str), encoding="utf-8")
    print(json.dumps({k: v for k, v in summary.items() if k not in ("copy", "real_books")}, indent=1, default=str))
    return 0


if __name__ == "__main__":
    sys.exit(main())
