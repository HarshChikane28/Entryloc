"""Runner for test v2: for each in-scope sample file, reset the test company, let the agent import the file
into TallyPrime, read the company back, and grade it against the answer key. Results go to D:\\ca-ai\\runs.

Usage: python -m ca_ai.bench.tally_run --agent v0 --run 1 [--company CA_AI_Test]
       python -m ca_ai.bench.tally_run --agent v2 --run 5 --company "CA AI LAB" [--model ministral-3:8b]

Agent v2 calls the model through Ollama at --ollama (default http://127.0.0.1:11434). For the Codespace set-up
that address is a port forwarded from the Codespace, so the sheet text leaves this PC: use it only with
Tally's public sample files, never with client data.
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

from .tally_grade import as_rows, grade, score

DATA = Path(r"D:\ca-ai\testdata\tally-samples")
RUNS = Path(r"D:\ca-ai\runs\test-v2")
PASS_MARK = 70.0  # Harsh's rule (2026-11-07)


class AgentV0:
    """Backend v0.1 as it stands: it can only read bank-statement layouts (date, narration, debit/credit)."""

    version = "v0.1 (bank-statement importer only)"

    def import_file(self, path: Path, tally, company: str) -> dict:
        from ..statements import StatementError, read_statement

        try:
            result = read_statement(path.read_bytes(), path.name)
        except StatementError as e:
            return {"posted": False, "reason": f"couldn't read the layout: {e}"}
        return {"posted": False, "reason": f"read {len(result.lines)} lines as a bank statement, but a statement "
                                           "import can't create these Tally records"}


class AgentV1:
    """Reads Tally's import layouts from their headers and writes them to TallyPrime (src/ca_ai/sheet_import.py)."""

    def __init__(self):
        from ..sheet_import import SheetImportAgent

        self.agent = SheetImportAgent(educational_mode=True)
        self.version = self.agent.version

    def import_file(self, path: Path, lab, company: str) -> dict:
        report = self.agent.import_file(path, lab)
        return {"posted": True, "reason": report.summary(), "report": report}


class AgentV2:
    """The local model reads each file and calls typed Tally tools (src/ca_ai/bench/model_agent.py)."""

    def __init__(self, model: str = "ministral-3:8b", ollama: str = "http://127.0.0.1:11434", replay: bool = False):
        from .model_agent import ModelSheetAgent, ReplaySheetAgent

        if replay:
            self.agent = ReplaySheetAgent(educational_mode=True)
        else:
            from ..llm import OllamaLLM

            self.agent = ModelSheetAgent(OllamaLLM(ollama, model, timeout=1800, seed=42, num_ctx=16384))
        self.version = self.agent.version

    def import_file(self, path: Path, lab, company: str) -> dict:
        report = self.agent.import_file(path, lab)
        calls = [c for c in report.model_calls if "seconds" in c]  # leave out retry notes
        return {"posted": True, "reason": report.summary(), "report": report,
                "model": {"replies": len(calls), "seconds": round(sum(c["seconds"] for c in calls), 1),
                          "prompt_tokens": sum(c.get("prompt_tokens") or 0 for c in calls),
                          "output_tokens": sum(c.get("output_tokens") or 0 for c in calls),
                          "tool_calls": len(report.tool_calls), "finished": report.finished,
                          "retries": len(report.model_calls) - len(calls)}}


AGENTS = {"v0": AgentV0, "v1": AgentV1, "v2": AgentV2, "v2-replay": lambda **kw: AgentV2(replay=True)}


def keep_awake() -> None:
    """Ask Windows not to idle-sleep while this process runs (released when it exits). Run 5 broke on
    2026-11-07 when the laptop went into Modern Standby. A closed lid still sleeps."""
    if sys.platform == "win32":
        import ctypes

        ES_CONTINUOUS, ES_SYSTEM_REQUIRED = 0x80000000, 0x00000001
        ctypes.windll.kernel32.SetThreadExecutionState(ES_CONTINUOUS | ES_SYSTEM_REQUIRED)


def _saved_entry(name: str, saved: dict) -> dict:
    """Rebuild a finished file's log entry from its saved report (for --resume)."""
    from .model_agent import ModelImportReport

    rep = saved["report"]
    calls = [c for c in rep.get("model_calls", []) if "seconds" in c]
    try:
        reason = ModelImportReport(**rep).summary()
    except TypeError:
        reason = "(from the saved report)"
    return {"file": name, "seconds": round(sum(c["seconds"] for c in calls), 2), "posted": True,
            "reason": reason + " [resumed: done before the restart]",
            "model": {"replies": len(calls), "seconds": round(sum(c["seconds"] for c in calls), 1),
                      "prompt_tokens": sum(c.get("prompt_tokens") or 0 for c in calls),
                      "output_tokens": sum(c.get("output_tokens") or 0 for c in calls),
                      "tool_calls": len(rep.get("tool_calls", [])), "finished": rep.get("finished")}}


def run(agent_name: str, run_no: int, company: str, only: list[str] | None = None, overwrite: bool = False,
        resume: bool = False, **agent_kwargs) -> dict:
    from dataclasses import asdict

    key = json.loads((DATA / "key" / "expected.json").read_text(encoding="utf-8"))
    files = {p.name: p for p in (DATA / "files").rglob("*.xlsx")}
    if only:
        missing = [n for n in only if n not in key["files"]]
        if missing:
            raise SystemExit(f"not in the answer key: {missing}")
        key = {**key, "files": {n: s for n, s in key["files"].items() if n in only}}
    # Replays and one-file tries are checks, not runs of the test, so they are kept apart from the runs.
    if agent_name == "v2-replay":
        out = RUNS / "checks" / f"replay-{run_no:02d}"
    elif only:
        out = RUNS / "checks" / f"try-{agent_name}-{run_no:02d}"
    else:
        out = RUNS / f"run-{run_no:02d}"
    keep_awake()
    if (out / "summary.json").exists() and not overwrite:
        raise SystemExit(f"{out} already has results; pick a new --run number or pass --overwrite")
    (out / "files").mkdir(parents=True, exist_ok=True)
    agent = AGENTS[agent_name](**agent_kwargs)
    lab = None
    if agent_name != "v0":  # v0 can't read these files, so it never reaches Tally
        from ..tally import TallyClient
        from .tally_lab import TallyLab

        lab = TallyLab(TallyClient("http://127.0.0.1:9000", timeout=120), company)
        lab.require_company()
        # Voucher numbering is set to Manual in Tally's own screens, not from code: altering voucher types over
        # XML left them incomplete and TallyPrime crashed afterwards (2026-11-07).
    started = datetime.now(timezone.utc)
    snapshots, log = {}, []
    for name in key["files"]:
        saved_path = out / "files" / f"{Path(name).stem}.json"
        if resume and saved_path.exists():  # finished before the run broke: keep its result
            saved = json.loads(saved_path.read_text(encoding="utf-8"))
            snapshots[name] = saved["tally_snapshot"]
            log.append(_saved_entry(name, saved))
            print(f"  {name}: kept from before the restart", flush=True)
            continue
        t0 = time.perf_counter()
        reset = None
        if lab is not None:
            lab.require_company()
            reset = lab.reset()
            before = lab.ledger_names()  # what the agent finds; the grader leaves these out of 'extra ledgers'
        outcome = agent.import_file(files[name], lab, company)
        if reset and reset["ledgers_left"]:
            outcome["reason"] += f" [company not fully emptied first: {', '.join(reset['ledgers_left'])} held by a refused voucher]"
        snapshots[name] = lab.snapshot() if lab is not None else {}  # v0: nothing posted, an empty company
        if lab is not None:
            snapshots[name]["ledgers_before"] = before
        report = outcome.pop("report", None)
        entry = {"file": name, "seconds": round(time.perf_counter() - t0, 2), **outcome}
        if report is not None:
            (out / "files" / f"{Path(name).stem}.json").write_text(json.dumps(
                {"report": asdict(report), "tally_snapshot": snapshots[name]}, indent=2, ensure_ascii=False, default=str),
                encoding="utf-8")
        log.append(entry)
        print(f"  {name}: {entry['reason']} ({entry['seconds']}s)", flush=True)
    if lab is not None:
        lab.reset()  # leave the test company empty
    checks = grade(key, snapshots)
    summary = score(checks)
    summary.update({
        "run": run_no, "agent": agent.version, "agent_key": agent_name, "company": company,
        "files_in_run": list(key["files"]),
        "started_utc": started.isoformat(timespec="seconds"),
        "finished_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "pass_mark_pct": PASS_MARK,
        "decision": ("at or above 70%: repeat up to 3 runs, then fine-tune" if summary["score_pct"] >= PASS_MARK
                     else "below 70%: tune the algorithm now, then run again"),
    })
    for row in summary["files"]:
        row["agent_note"] = next((entry.get("reason", "") for entry in log if entry["file"] == row["file"]), "")
    (out / "summary.json").write_text(json.dumps(summary, indent=2, ensure_ascii=False), encoding="utf-8")
    (out / "agent_log.json").write_text(json.dumps(log, indent=2, ensure_ascii=False), encoding="utf-8")
    with (out / "checks.jsonl").open("w", encoding="utf-8") as fh:
        for row in as_rows(checks):
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")
    return summary


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--agent", default="v0", choices=sorted(AGENTS))
    ap.add_argument("--run", type=int, required=True)
    ap.add_argument("--company", default="CA_AI_Test")
    ap.add_argument("--model", default="ministral-3:8b", help="agent v2 only")
    ap.add_argument("--ollama", default="http://127.0.0.1:11434", help="agent v2 only")
    ap.add_argument("--only", action="append", help="run just this file (repeatable)")
    ap.add_argument("--overwrite", action="store_true")
    ap.add_argument("--resume", action="store_true", help="keep files a broken run already finished")
    args = ap.parse_args(argv)
    extra = {"model": args.model, "ollama": args.ollama} if args.agent == "v2" else {}
    summary = run(args.agent, args.run, args.company, only=args.only, overwrite=args.overwrite,
                  resume=args.resume, **extra)
    print(json.dumps({k: v for k, v in summary.items() if k != "files"}, indent=2, ensure_ascii=False))
    for row in summary["files"]:
        print(f"  {row['score_pct']!s:>5}%  {row['passed']:>3}/{row['checks']:<3}  {row['file']}  — {row['agent_note'][:90]}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
