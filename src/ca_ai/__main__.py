"""Command line.

  python -m ca_ai serve                      the local API on http://127.0.0.1:8765 (docs at /docs)
  python -m ca_ai eval --data D:\\ca-ai\\testdata [--learn] [--runs 3]
  python -m ca_ai verify-log                 check the audit log's hash chain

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
    ok, problems = AuditLog(settings.audit_path).verify()
    print("audit log OK" if ok else "audit log BROKEN:\n" + "\n".join(problems))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
