"""Jobs: step 2 of the 2026-11-16 plan (Harsh: "the direct control of tally to mistral is still missing and has to be
tested ... it is checked by the claude before entering").

A job runs with nobody in between:
1. **Copy.** The local model (Ministral) reads a Tally import sheet and calls the typed Tally tools (list ledgers,
   create ledger, create voucher; bench/model_agent.py, tuned in rounds 1-3). Every call goes to the copy company only,
   behind the same guards as in test v2 (dates and names must be in the sheet, real groups only, no overwriting, no
   repeated voucher numbers, educational-mode dates left out). Every tool call is written to the audit log.
2. **Review.** The CA sees the list: what reached the copy, what Tally refused there, what was held for the CA, what
   was left out.
3. **Real books.** After the CA approves and confirms, the same entries are sent to the real books, checked again
   against the real books first: a ledger there under another group or with another opening balance is never
   overwritten, a voucher whose number is taken there is never posted, and a voucher using a held ledger waits too.

The model never writes XML and never touches the real books. Bank statements keep their own flow (batches), where the
model maps lines and may propose new ledgers.
"""
from __future__ import annotations

import time
import xml.etree.ElementTree as ET
from dataclasses import asdict
from decimal import Decimal
from pathlib import Path
from typing import Callable

from .guards import ledger_conflict, remember_voucher, voucher_clash
from .llm import LLMError, OllamaLLM
from .store import Job, NotFound, now_utc

Progress = Callable[[str], None]


def _quiet(_message: str) -> None:
    pass


def _norm(text: object) -> str:
    return " ".join(str(text or "").split()).casefold()


def open_company(client, name: str, progress: Progress = _quiet):
    """A Tally company the product writes to through the tools. It can't be emptied: the test lab's reset is refused."""
    from .bench.tally_lab import TallyLab

    class ProductCompany(TallyLab):
        def reset(self):  # the graded test empties its company; the product never does
            raise RuntimeError("the product never empties a Tally company")

        def use_manual_numbering(self, *args, **kwargs):
            raise RuntimeError("the product doesn't change voucher types")

        def import_xml(self, report, body):
            outcome, raw = super().import_xml(report, body)
            progress(f"  {self.company}: {_label(body)} → "
                     f"{'done' if outcome.ok and (outcome.created + outcome.altered) else 'refused ' + '; '.join(outcome.line_errors[:1])}")
            return outcome, raw

    return ProductCompany(client, name, books_from=client.books_from(name))


def _label(body: str) -> str:
    try:
        el = ET.fromstring(body)
    except ET.ParseError:
        return "entry"
    if el.tag == "LEDGER":
        return f"ledger {el.get('NAME')} ({el.findtext('PARENT') or ''})"
    if el.tag == "VOUCHER":
        number = el.findtext("VOUCHERNUMBER") or "(no number)"
        return f"{el.get('VCHTYPE')} {number} on {el.findtext('DATE')}"
    return el.tag.lower()


def _opening(el: ET.Element) -> tuple[Decimal, str] | None:
    text = (el.findtext("OPENINGBALANCE") or "").strip()
    if not text:
        return None
    value = Decimal(text)
    return (abs(value), "Dr" if value < 0 else "Cr") if value else None


class Jobs:
    def __init__(self, service, llm_factory: Callable[[], object] | None = None, progress: Progress = _quiet):
        self.svc = service
        self.progress = progress
        settings = service.settings
        self.llm_factory = llm_factory or (lambda: OllamaLLM(settings.ollama_url, settings.model, timeout=1800, seed=42,
                                                             num_ctx=16384))

    # ---- helpers
    def _job(self, job_id: int) -> Job:
        from .service import WorkflowError

        try:
            return self.svc.store.get_job(job_id)
        except NotFound:
            raise WorkflowError(f"job {job_id} not found", 404) from None

    def view(self, job_id: int) -> dict:
        job = self._job(job_id)
        rep = job.report or {}
        requests = rep.get("requests", [])
        calls = [c for c in rep.get("model_calls", []) if "seconds" in c]
        return {
            "id": job.id, "company_id": job.company_id, "kind": job.kind, "source_file": job.source_file,
            "status": job.status, "model": job.model, "created_at": job.created_at, "finished_at": job.finished_at,
            "approved_by": job.approved_by, "approved_at": job.approved_at, "error": job.error,
            "summary": {
                "in_copy": sum(r["ok"] for r in requests),
                "ledgers_in_copy": sum(r["ok"] and r["kind"] == "ledger" for r in requests),
                "vouchers_in_copy": sum(r["ok"] and r["kind"] == "voucher" for r in requests),
                "refused_in_copy": sum(not r["ok"] for r in requests),
                "held_for_ca": len(rep.get("flags", [])),
                "left_out_educational": len(rep.get("skipped_educational", [])),
                "tool_calls": len(rep.get("tool_calls", [])),
                "model_seconds": round(sum(c["seconds"] for c in calls), 1),
                "model_finished": rep.get("finished"),
            },
            "items": [{"n": i + 1, "kind": r["kind"], "label": r["label"], "in_copy": r["ok"],
                       "copy_errors": r.get("line_errors", [])} for i, r in enumerate(requests)],
            "held_for_ca": rep.get("flags", []),
            "left_out": rep.get("skipped_educational", []),
            "model_answer": rep.get("answer", ""),
            "live_result": job.live_result,
        }

    def list(self, company_id: int) -> list[dict]:
        self.svc._company(company_id)
        return [{"id": j.id, "status": j.status, "source_file": j.source_file, "created_at": j.created_at}
                for j in self.svc.store.list_jobs(company_id)]

    # ---- 1. the model works the file into the copy company
    def start(self, company_id: int, path: Path) -> int:
        from .service import WorkflowError

        company = self.svc._company(company_id)
        if self.svc.tally is None:
            raise WorkflowError("Tally isn't configured", 503)
        path = Path(path)
        if path.suffix.lower() not in (".xlsx", ".xlsm"):
            raise WorkflowError("a job takes a Tally import sheet (.xlsx); bank statements go through batches")
        llm = self.llm_factory()
        job_id = self.svc.store.create_job(company.id, "tally_sheet", path.name, getattr(llm, "model", "") or "")
        self.svc.audit.append("system", "job_started", {"job_id": job_id, "company_id": company.id, "file": path.name,
                                                        "copy_company": company.shadow_company,
                                                        "model": getattr(llm, "model", None)})
        return job_id

    def run(self, job_id: int, path: Path) -> dict:
        from .bench.model_agent import ModelSheetAgent

        job = self._job(job_id)
        company = self.svc._company(job.company_id)
        llm = self.llm_factory()
        t0 = time.perf_counter()
        try:
            copy = open_company(self.svc.tally, company.shadow_company, self.progress)
            copy.require_company()
            self.progress(f"Ministral is working {Path(path).name} into the copy company {company.shadow_company!r}…")
            agent = ModelSheetAgent(llm, educational_mode=self.svc.settings.tally_educational_mode)
            report = asdict(agent.import_file(Path(path), copy))
        except (LLMError, RuntimeError, OSError) as e:
            self.svc.store.update_job(job_id, status="failed", error=str(e), finished_at=now_utc())
            self.svc.audit.append("system", "job_failed", {"job_id": job_id, "error": str(e)})
            raise
        for call in report.get("tool_calls", []):
            self.svc.audit.append("ai", "tool_call", {"job_id": job_id, "model": getattr(llm, "model", None), **call})
        self.svc.store.update_job(job_id, status="copy_posted", report=report, finished_at=now_utc())
        view = self.view(job_id)
        self.svc.audit.append("system", "job_copy_posted", {"job_id": job_id, **view["summary"],
                                                            "seconds": round(time.perf_counter() - t0, 1)})
        return view

    # ---- 2. the CA approves
    def approve(self, job_id: int, reviewer: str) -> dict:
        from .service import WorkflowError

        job = self._job(job_id)
        reviewer = " ".join((reviewer or "").split())
        if not reviewer:
            raise WorkflowError("the approver's name is required")
        if job.status != "copy_posted":
            raise WorkflowError(f"job {job_id} is {job.status}; only a job whose entries reached the copy can be approved", 409)
        self.svc.store.update_job(job_id, status="approved", approved_by=reviewer, approved_at=now_utc())
        self.svc.audit.append(f"ca:{reviewer}", "job_approved", {"job_id": job_id})
        return self.view(job_id)

    # ---- 3. the same entries go to the real books, checked against the real books first
    def post_live(self, job_id: int, reviewer: str, confirm: bool) -> dict:
        from .service import WorkflowError

        if not confirm:
            raise WorkflowError("posting to the live books needs confirm=true")
        job = self._job(job_id)
        if job.status != "approved":
            raise WorkflowError("only an approved job can be posted to the live books", 409)
        company = self.svc._company(job.company_id)
        real = open_company(self.svc.tally, company.tally_company, self.progress)
        real.require_company()
        self.progress(f"Sending the approved entries to the real books {company.tally_company!r}…")
        brief, numbers = real.ledger_brief(), real.voucher_keys()
        copy_brief = open_company(self.svc.tally, company.shadow_company).ledger_brief()
        held_ledgers: set[str] = set()
        results = []
        for req in [r for r in (job.report or {}).get("requests", []) if r["ok"]]:
            el = ET.fromstring(req["xml"])
            result = {"kind": req["kind"], "label": req["label"]}
            if el.tag == "LEDGER":
                name = " ".join((el.get("NAME") or "").split())
                have = brief.get(_norm(name))
                why = ledger_conflict(have, el.findtext("PARENT") or "", _opening(el)) if have else None
                if why:
                    held_ledgers.add(_norm(name))
                    results.append({**result, "status": "held", "reason": f"{why}; left as it is in the real books"})
                    continue
                el.set("ACTION", "Alter" if have else "Create")
                for applicable in el.iter("APPLICABLEFROM"):  # the real company's own start date
                    applicable.text = real.books_from
                kind = "All Masters"
            else:
                vtype, number = el.get("VCHTYPE") or "", el.findtext("VOUCHERNUMBER") or ""
                clash = voucher_clash(numbers, vtype, number)
                used = {e.findtext("LEDGERNAME") or "" for e in el.iter("ALLLEDGERENTRIES.LIST")}
                uses_held = sorted(n for n in used if _norm(n) in held_ledgers)
                # Every ledger must be in the real books under the group it has in the copy, or the voucher would
                # post against a different ledger than the one the CA reviewed.
                differ = sorted(n for n in used if _norm(n) not in held_ledgers and (
                    _norm(n) not in brief or _norm((copy_brief.get(_norm(n)) or {}).get("group"))
                    != _norm(brief[_norm(n)].get("group"))))
                if clash or uses_held or differ:
                    reason = clash or (f"uses {', '.join(uses_held)}, held for the CA" if uses_held else
                                       "; ".join(f"{n} is " + (f"under {brief[_norm(n)]['group']!r} in the real books, "
                                                 f"{(copy_brief.get(_norm(n)) or {}).get('group')!r} in the copy"
                                                 if _norm(n) in brief else "not in the real books") for n in differ))
                    results.append({**result, "status": "held", "reason": reason})
                    continue
                kind = "Vouchers"
            outcome, _ = real.import_xml(kind, ET.tostring(el, encoding="unicode"))
            ok = outcome.ok and (outcome.created + outcome.altered) > 0
            results.append({**result, "status": "posted" if ok else "refused",
                             "reason": "; ".join(outcome.line_errors) or ("" if ok else "Tally gave no reason")})
            if ok and el.tag == "LEDGER":
                brief[_norm(el.get("NAME"))] = {"name": el.get("NAME"), "group": el.findtext("PARENT") or "",
                                                "opening": ""}
            elif ok:
                remember_voucher(numbers, el.get("VCHTYPE") or "", el.findtext("VOUCHERNUMBER") or "",
                                 el.findtext("DATE") or "")
        refused = [r for r in results if r["status"] == "refused"]
        live = {"company": company.tally_company, "at": now_utc(), "items": results,
                "posted": sum(r["status"] == "posted" for r in results),
                "held": sum(r["status"] == "held" for r in results), "refused": len(refused)}
        # post_failed is locked, like a batch: check Tally before doing anything else.
        self.svc.store.update_job(job_id, status="post_failed" if refused else "posted", live_result=live)
        self.svc.audit.append(f"ca:{reviewer}", "job_posted_live", {"job_id": job_id, **{k: v for k, v in live.items()
                                                                                           if k != "items"}})
        return self.view(job_id)
