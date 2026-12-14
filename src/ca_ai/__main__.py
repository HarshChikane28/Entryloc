"""Command line.

  python -m ca_ai serve                      the local API on http://127.0.0.1:8765 (docs at /docs)
  python -m ca_ai eval --data D:\\ca-ai\\testdata [--learn] [--runs 3]
  python -m ca_ai verify-log                 check the audit log's hash chain
  python -m ca_ai job run --tally "CA AI LAB" --copy "CA_AI_Test" --file <sheet.xlsx>
                                             the model works a Tally import sheet into the copy company
  python -m ca_ai job show <id>              what reached the copy, what was held, what was left out
  python -m ca_ai job approve <id> --by "CA name"
  python -m ca_ai job post-live <id> --by "CA name" --confirm
  python -m ca_ai qb connect | status | accounts | create-account | post-test | disconnect
                                             QuickBooks Online, sandbox only (keys in ~/.entryloc)

Settings come from environment variables: CA_AI_DATA_DIR, CA_AI_MODEL, CA_AI_OLLAMA_URL, CA_AI_TALLY_URL,
CA_AI_TALLY_EDUCATIONAL (1 or 0).
"""
from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

from .audit import AuditLog
from .config import Settings


def _eval(args: argparse.Namespace, settings: Settings) -> int:
    from .evaluate import default_bank_ledger, evaluate, load_golden
    from .llm import OllamaLLM

    ledgers, lines = load_golden(Path(args.data))
    bank = args.bank_ledger or default_bank_ledger(ledgers)
    if not bank:
        print("Name the bank account ledger with --bank-ledger (no ledger has the group 'Bank Accounts').")
        return 2
    model = args.model or settings.model
    out = Path(args.out) / f"eval-{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')}"
    out.mkdir(parents=True, exist_ok=True)
    summaries = []
    for run in range(1, args.runs + 1):
        llm = OllamaLLM(settings.ollama_url, model, seed=run)
        result = evaluate(llm, ledgers, lines, bank, learn=args.learn)
        summary = {"run": run, "seed": run, "model": model, "learn": args.learn, **result.summary()}
        summaries.append(summary)
        with (out / f"run{run}.jsonl").open("w", encoding="utf-8") as fh:
            for item in result.items:
                fh.write(json.dumps(item, ensure_ascii=False) + "\n")
        print(json.dumps(summary, ensure_ascii=False))
    (out / "summary.json").write_text(json.dumps(summaries, indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"Results written to {out}")
    return 0


def _print_job(view: dict) -> None:
    s = view["summary"]
    print(f"\nJob {view['id']}: {view['source_file']}, status {view['status']}" +
          (f" (error: {view['error']})" if view.get("error") else ""))
    print(f"  In the copy: {s['ledgers_in_copy']} ledgers, {s['vouchers_in_copy']} vouchers; refused there: "
          f"{s['refused_in_copy']}; held for the CA: {s['held_for_ca']}; left out (educational dates): "
          f"{s['left_out_educational']}")
    print(f"  Model: {view['model']}, {s['tool_calls']} tool calls, {s['model_seconds']} s")
    for item in view["items"]:
        mark = "ok " if item["in_copy"] else "NO "
        print(f"  {mark} {item['label']}" + (f"  ({'; '.join(item['copy_errors'][:1])})" if item["copy_errors"] else ""))
    for flag in view["held_for_ca"]:
        print(f"  HELD {flag}")
    for left in view["left_out"]:
        print(f"  LEFT OUT {left}")
    if view.get("model_answer"):  # the model's own last word, e.g. what it skipped and why
        print("  Model says: " + " ".join(view["model_answer"].split()))
    if view.get("live_result"):
        live = view["live_result"]
        print(f"  Real books {live['company']!r}: {live['posted']} posted, {live['held']} held, {live['refused']} refused")
        for item in live["items"]:
            print(f"    {item['status']:<7} {item['label']}" + (f"  ({item['reason']})" if item.get("reason") else ""))


def _job(args: argparse.Namespace, settings: Settings) -> int:
    from .bench.tally_run import keep_awake
    from .jobs import Jobs
    from .service import Service, WorkflowError

    keep_awake()  # a job can take many minutes; a sleeping laptop drops the model's connection
    svc = Service.from_settings(settings)
    jobs = Jobs(svc, progress=lambda m: print(m, flush=True))
    try:
        if args.job_command == "run":
            company = next((c for c in svc.store.list_companies()
                            if c.tally_company == args.tally and c.shadow_company == args.copy), None)
            cid = company.id if company else svc.create_company(args.tally, args.tally, args.copy)["id"]
            if not svc.store.get_ledgers(cid):
                svc.sync_ledgers_from_tally(cid)
            job_id = jobs.start(cid, Path(args.file))
            view = jobs.run(job_id, Path(args.file))
            _print_job(view)
            print(f"\nNext: check the copy company in TallyPrime, then\n"
                  f"  python -m ca_ai job approve {job_id} --by \"<CA name>\"")
        elif args.job_command == "show":
            _print_job(jobs.view(args.id))
        elif args.job_command == "approve":
            _print_job(jobs.approve(args.id, args.by))
            print(f"\nNext: python -m ca_ai job post-live {args.id} --by \"{args.by}\" --confirm")
        else:
            _print_job(jobs.post_live(args.id, args.by, args.confirm))
    except WorkflowError as e:
        print(f"Stopped: {e.message}" + "".join(f"\n  - {p}" for p in e.problems))
        return 1
    return 0


def _qb(args: argparse.Namespace, settings: Settings) -> int:
    """QuickBooks Online, sandbox only (2026-11-18). App keys come from a file Harsh creates; tokens are never shown."""
    from datetime import date
    from decimal import Decimal

    from . import quickbooks as qb
    from .vouchers import Entry, Voucher

    audit = AuditLog(settings.audit_path)
    try:
        keys = qb.AppKeys.load()
        store = qb.TokenStore()
        oauth = qb.OAuth(keys, store)
        if args.qb_command == "connect":
            print("Opening Intuit's sign-in page in your browser. Sign in there, pick the sandbox company, "
                  "click Connect." + (" (Waiting up to 5 minutes.)" if keys.catches_locally else ""))
            realm = qb.connect_in_browser(oauth) if keys.catches_locally else qb.connect_by_paste(oauth)
            name = qb.QuickBooksClient(oauth, realm).company_name()
            audit.append("ca", "quickbooks_connected", {"realm_id": realm, "company": name,
                                                        "environment": keys.environment})
            print(f"Connected: {name} (company id {realm}, {keys.environment}).")
            return 0
        if args.qb_command == "status":
            rows = store.status()
            print("\n".join(f"{r['realm_id']} ({r['environment']}): access token {r['access_valid_for_min']} min, "
                            f"connection {r['refresh_valid_for_days']} days" for r in rows) or "Nothing connected.")
            return 0
        connected = [r["realm_id"] for r in store.status()]
        realm = args.realm or (connected[0] if len(connected) == 1 else None)
        if not realm:
            print("Name the company with --realm (connected: " + (", ".join(connected) or "none") + ").")
            return 2
        client = qb.QuickBooksClient(oauth, realm)
        if args.qb_command == "disconnect":
            oauth.disconnect(realm)
            audit.append("ca", "quickbooks_disconnected", {"realm_id": realm})
            print(f"Disconnected {realm}; its tokens are revoked and deleted.")
        elif args.qb_command == "accounts":
            for a in sorted(client.accounts(), key=lambda a: (a["type"] or "", a["full_name"])):
                print(f"{a['type'] or '':24} {a['full_name']}{'' if a['active'] else '  (inactive)'}")
        elif args.qb_command == "create-account":
            a = client.create_account(args.name, args.type, args.sub_type)
            if not a["already_there"]:
                audit.append("ca", "quickbooks_account_created", {"realm_id": realm, "by": args.by, **a})
            print(("Already there: " if a["already_there"] else "Created: ") + f"{a['full_name']} ({a['type']})")
        elif args.qb_command == "post-test":
            # One small entry end to end on the sandbox: an expense account (created if missing) against a bank.
            accounts = client.accounts()
            bank = next((a for a in accounts if a["type"] == "Bank" and a["active"]), None)
            if bank is None:
                print("The sandbox company has no active Bank account.")
                return 1
            exp = client.create_account("Entryloc Test Expense", "Expense")
            amount = Decimal(args.amount)
            v = Voucher("Journal", date.today(), "Entryloc sandbox test entry (synthetic)",
                        [Entry(exp["full_name"], amount), Entry(bank["full_name"], -amount)],
                        number=f"EL-T-{datetime.now():%y%m%d%H%M}")
            by_name = {a["full_name"]: a for a in client.accounts()}
            payload = qb.journal_entry_payload(v, by_name)
            result = client.post_journal_entry(payload)
            audit.append("ca", "quickbooks_entry_posted", {"realm_id": realm, "by": args.by,
                                                           "doc_number": result["doc_number"], "id": result["id"],
                                                           "read_back_ok": result["read_back_ok"]})
            print(json.dumps({"account_created": not exp["already_there"], "bank": bank["full_name"],
                              "entry": {"number": result["doc_number"], "id": result["id"], "date": v.date.isoformat(),
                                        "debit": [exp["full_name"], str(amount)],
                                        "credit": [bank["full_name"], str(amount)]},
                              "read_back_ok": result["read_back_ok"]}, indent=2))
            return 0 if result["read_back_ok"] else 1
    except qb.QuickBooksError as e:
        print(f"Stopped: {e}" + "".join(f"\n  - {p}" for p in e.problems))
        return 1
    except KeyboardInterrupt:
        print("\nStopped (Ctrl+C). Nothing was saved.")
        return 130
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m ca_ai", description="CA AI backend (local only)")
    sub = parser.add_subparsers(dest="command", required=True)
    serve = sub.add_parser("serve", help="run the local API on 127.0.0.1")
    serve.add_argument("--port", type=int, default=8765)
    ev = sub.add_parser("eval", help="score ledger mapping on a golden set")
    ev.add_argument("--data", required=True, help="folder with ledgers*.csv and bank_lines*.csv")
    ev.add_argument("--bank-ledger", help="the statement's bank ledger (default: the first 'Bank Accounts' ledger)")
    ev.add_argument("--learn", action="store_true", help="teach the memory the right answer after each line")
    ev.add_argument("--model", help="Ollama model tag (default: CA_AI_MODEL or ministral-3:8b)")
    ev.add_argument("--runs", type=int, default=1, help="repeat with seeds 1..N to see the spread")
    ev.add_argument("--out", default="runs", help="where to write results")
    sub.add_parser("verify-log", help="check the audit log's hash chain")
    job = sub.add_parser("job", help="the model works a Tally import sheet into the copy company")
    jsub = job.add_subparsers(dest="job_command", required=True)
    run = jsub.add_parser("run")
    run.add_argument("--tally", required=True, help="the real books: the Tally company's name")
    run.add_argument("--copy", required=True, help="the copy company in Tally")
    run.add_argument("--file", required=True)
    for name in ("show", "approve", "post-live"):
        cmd = jsub.add_parser(name)
        cmd.add_argument("id", type=int)
        if name != "show":
            cmd.add_argument("--by", required=True, help="the CA's name")
        if name == "post-live":
            cmd.add_argument("--confirm", action="store_true", help="needed to write to the real books")
    qbp = sub.add_parser("qb", help="QuickBooks Online (sandbox only)")
    qsub = qbp.add_subparsers(dest="qb_command", required=True)
    qsub.add_parser("connect", help="sign in on Intuit's page and connect a sandbox company")
    qsub.add_parser("status", help="connected companies and how long the connection lasts")
    for name in ("accounts", "disconnect", "create-account", "post-test"):
        cmd = qsub.add_parser(name)
        cmd.add_argument("--realm", help="the company id (default: the only connected one)")
        if name == "create-account":
            cmd.add_argument("--name", required=True)
            cmd.add_argument("--type", required=True, help="a QuickBooks account type, e.g. Expense, Income, Bank")
            cmd.add_argument("--sub-type")
        if name in ("create-account", "post-test"):
            cmd.add_argument("--by", required=True, help="who is doing this")
        if name == "post-test":
            cmd.add_argument("--amount", default="100.00")
    args = parser.parse_args(argv)
    settings = Settings.from_env()

    if args.command == "serve":
        import uvicorn

        from .api import create_app
        from .service import Service

        uvicorn.run(create_app(Service.from_settings(settings)), host="127.0.0.1", port=args.port)
        return 0
    if args.command == "eval":
        return _eval(args, settings)
    if args.command == "job":
        return _job(args, settings)
    if args.command == "qb":
        return _qb(args, settings)
    ok, problems = AuditLog(settings.audit_path).verify()
    print("audit log OK" if ok else "audit log BROKEN:\n" + "\n".join(problems))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
