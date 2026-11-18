"""Check that everything agent v2 needs is reachable before a run: the model (through Ollama, usually a port
forwarded from the Codespace) and TallyPrime's test company on this PC.

Usage: python -m ca_ai.bench.bridge_check [--company "CA AI LAB"] [--model ministral-3:8b] [--skip-model-call]
Exit code 0 means every check passed.
"""
from __future__ import annotations

import argparse
import json
import sys
import time

from ..config import LOCAL_OPENER


def _get(url: str, timeout: float = 5) -> dict:
    with LOCAL_OPENER.open(url, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--ollama", default="http://127.0.0.1:11434")
    ap.add_argument("--model", default="ministral-3:8b")
    ap.add_argument("--tally", default="http://127.0.0.1:9000")
    ap.add_argument("--company", default="CA AI LAB")
    ap.add_argument("--skip-model-call", action="store_true", help="don't ask the model a test question")
    args = ap.parse_args(argv)
    failed = 0

    def report(ok: bool, what: str, fix: str = "") -> None:
        nonlocal failed
        failed += not ok
        print(f"[{'PASS' if ok else 'FAIL'}] {what}" + ("" if ok or not fix else f"\n       → {fix}"), flush=True)

    # 1. Ollama answers on this PC's port (forwarded from the Codespace)
    try:
        version = _get(f"{args.ollama}/api/version")["version"]
        report(True, f"Ollama answers at {args.ollama} (version {version})")
    except Exception as e:  # noqa: BLE001 - any failure means the bridge is down
        report(False, f"Ollama doesn't answer at {args.ollama} ({e})",
               "start the Codespace tunnel (guide step 3) and keep that terminal open")
        version = None
    # 2. The model is downloaded there
    if version:
        names = [m["name"] for m in _get(f"{args.ollama}/api/tags").get("models", [])]
        report(args.model in names, f"model {args.model} is downloaded" + ("" if args.model in names else
                                                                        f" (found: {', '.join(names) or 'none'})"),
               f"in the Codespace run: ollama pull {args.model}")
        # 3. The model can call a tool
        if args.model in names and not args.skip_model_call:
            from ..llm import OllamaLLM

            llm = OllamaLLM(args.ollama, args.model, timeout=600)
            tool = {"type": "function", "function": {"name": "list_ledgers", "description": "List the ledgers.",
                                                     "parameters": {"type": "object", "properties": {}}}}
            t0 = time.perf_counter()
            try:
                reply = llm.chat([{"role": "user", "content": "Call the list_ledgers tool."}], tools=[tool], max_tokens=60)
                secs = time.perf_counter() - t0
                called = [c.get("function", {}).get("name") for c in reply.tool_calls]
                report("list_ledgers" in called, f"the model called a tool ({secs:.0f}s, first call includes loading "
                                                 f"the model): {called or reply.content[:80]!r}",
                       "check the Codespace terminal: is `ollama serve` running?")
            except Exception as e:  # noqa: BLE001
                report(False, f"the model didn't answer ({e})", "check the Codespace (guide step 2)")
    # 4. TallyPrime answers and the test company is open
    try:
        from ..tally import TallyClient
        from .tally_lab import TallyLab

        lab = TallyLab(TallyClient(args.tally, timeout=30), args.company)
        loaded = lab.loaded_companies()
        report(True, f"TallyPrime answers at {args.tally} (companies open: {', '.join(loaded) or 'none'})")
        report(args.company in loaded, f"company {args.company!r} is open in TallyPrime",
               f"open {args.company!r} in TallyPrime (F3: Select Company)")
    except Exception as e:  # noqa: BLE001
        report(False, f"TallyPrime doesn't answer at {args.tally} ({e})",
               "open TallyPrime; check F1: Help → Settings → Connectivity: TallyPrime acts as Server, port 9000")
    print("ALL CHECKS PASSED" if not failed else f"{failed} CHECK(S) FAILED")
    return 0 if not failed else 1


if __name__ == "__main__":
    sys.exit(main())
