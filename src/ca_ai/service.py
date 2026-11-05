"""The workflow: import → map → CA review → checks → shadow company → CA approval → live books.

The model decides, code acts, the sandbox (the shadow Tally company) checks, the CA approves.
Every step is written to the hash-chained audit log.
"""
from __future__ import annotations

from dataclasses import asdict
from pathlib import Path
from typing import Sequence

from . import __version__
from .agent import Agent, ToolExample, ToolRegistry, load_examples
from .audit import AuditLog
from .checks import Check, run_checks
from .config import Settings
from .ledgers import Ledger, clean_ledgers
from .llm import LLM, LLMError, OllamaLLM
from .mapping import LedgerMapper
from .memory import Memory
from .statements import StatementError, read_statement
from .store import Batch, BatchLine, Company, NotFound, Store, now_utc
from .tally import TallyClient, TallyError, vouchers_xml
from .tools import builtin_tools
from .vouchers import Voucher, voucher_for_line

TOOL_EXAMPLES = Path(__file__).parent / "teach" / "tool_examples.json"
LOCKED = {"approved", "posted", "post_failed"}


class WorkflowError(Exception):
    def __init__(self, message: str, status: int = 400, problems: Sequence[str] = ()):
        super().__init__(message)
        self.message = message
        self.status = status
        self.problems = list(problems)


def _money(value) -> str | None:
    return None if value is None else str(value)


class Service:
    def __init__(self, settings: Settings, store: Store, audit: AuditLog, llm: LLM | None,
                 tally: TallyClient | None, tool_examples: Sequence[ToolExample] = ()):
        self.settings = settings
        self.store = store
        self.audit = audit
        self.llm = llm
        self.tally = tally
        self.memory = Memory(store)
        self.tool_examples = list(tool_examples)

    @classmethod
    def from_settings(cls, settings: Settings) -> "Service":
        settings.data_dir.mkdir(parents=True, exist_ok=True)
        return cls(settings, Store(settings.db_path), AuditLog(settings.audit_path),
                   OllamaLLM(settings.ollama_url, settings.model), TallyClient(settings.tally_url),
                   load_examples(TOOL_EXAMPLES))

    # ---- helpers
    def _company(self, company_id: int) -> Company:
        try:
            return self.store.get_company(company_id)
        except NotFound:
            raise WorkflowError(f"company {company_id} not found", 404) from None

    def _batch(self, batch_id: int) -> Batch:
        try:
            return self.store.get_batch(batch_id)
        except NotFound:
            raise WorkflowError(f"batch {batch_id} not found", 404) from None

    def _checks(self, batch: Batch, lines: Sequence[BatchLine] | None = None) -> list[Check]:
        lines = self.store.get_lines(batch.id) if lines is None else lines
        return run_checks(lines, self.store.get_ledgers(batch.company_id), batch.bank_ledger,
                          batch.import_problems, self.settings.tally_educational_mode)

    def _vouchers(self, batch: Batch) -> list[Voucher]:
        by_name = {led.name: led for led in self.store.get_ledgers(batch.company_id)}
        vouchers = []
        for ln in self.store.get_lines(batch.id):
            if not ln.ledger or ln.ledger not in by_name:
                raise WorkflowError(f"line {ln.line_no} has no valid ledger yet", 409)
            vouchers.append(voucher_for_line(ln.to_statement_line(), ln.ledger, batch.bank_ledger,
                                             by_name[ln.ledger].is_cash_or_bank))
        return vouchers

    def health(self) -> dict:
        ok, problems = self.audit.verify()
        available = getattr(self.llm, "available", None)
        return {
            "status": "ok",
            "version": __version__,
            "model": getattr(self.llm, "model", None),
            "ollama_running": available() if callable(available) else None,
            "tally_running": self.tally.is_running() if self.tally is not None else None,
            "audit_log": "ok" if ok else "broken",
            "audit_problems": problems[:5],
        }

    # ---- companies and ledger lists
    def companies(self) -> list[dict]:
        return [asdict(c) for c in self.store.list_companies()]

    def company(self, company_id: int) -> dict:
        return asdict(self._company(company_id))

    def create_company(self, name: str, tally_company: str | None = None, shadow_company: str | None = None) -> dict:
        name = " ".join((name or "").split())
        if not name:
            raise WorkflowError("the company name is empty")
        tally_company = " ".join((tally_company or name).split())
        shadow_company = " ".join((shadow_company or f"{tally_company} (Shadow)").split())
        if shadow_company.lower() == tally_company.lower():
            raise WorkflowError("the shadow company must be a different Tally company from the live one")
        company = self.store.create_company(name, tally_company, shadow_company)
        self.audit.append("system", "company_created", asdict(company))
        return asdict(company)

    def ledgers(self, company_id: int) -> list[dict]:
        self._company(company_id)
        return [asdict(led) | {"is_cash_or_bank": led.is_cash_or_bank} for led in self.store.get_ledgers(company_id)]

    def set_ledgers(self, company_id: int, ledgers: Sequence[Ledger], source: str) -> dict:
        self._company(company_id)
        cleaned = clean_ledgers(ledgers)
        if not cleaned:
            raise WorkflowError("the ledger list is empty")
        count = self.store.set_ledgers(company_id, cleaned)
        self.audit.append("system", "ledgers_set", {"company_id": company_id, "count": count, "source": source})
        return {"company_id": company_id, "count": count}

    def sync_ledgers_from_tally(self, company_id: int) -> dict:
        company = self._company(company_id)
        if self.tally is None:
            raise WorkflowError("Tally isn't configured", 503)
        try:
            ledgers = self.tally.fetch_ledgers(company.tally_company)
        except TallyError as e:
            raise WorkflowError(str(e), 503) from None
        return self.set_ledgers(company_id, ledgers, source=f"Tally company {company.tally_company!r}")

    # ---- statement batches
    def batches(self, company_id: int) -> list[dict]:
        self._company(company_id)
        return [{"id": b.id, "status": b.status, "source_file": b.source_file, "bank_ledger": b.bank_ledger,
                 "created_at": b.created_at} for b in self.store.list_batches(company_id)]

    def create_batch(self, company_id: int, filename: str, data: bytes, bank_ledger: str) -> dict:
        """Import a statement. Mapping happens next, in map_batch (the API runs it in the background)."""
        self._company(company_id)
        names = {led.name for led in self.store.get_ledgers(company_id)}
        if not names:
            raise WorkflowError("upload or sync the client's ledger list first")
        if bank_ledger not in names:
            raise WorkflowError(f"bank ledger {bank_ledger!r} isn't in the ledger list")
        try:
            result = read_statement(data, filename)
        except StatementError as e:
            raise WorkflowError(str(e)) from None
        if not result.lines:
            raise WorkflowError("no transactions found in the statement", problems=result.problems)
        batch_id = self.store.create_batch(company_id, bank_ledger, filename, result.problems, result.lines)
        self.audit.append("system", "statement_imported", {
            "batch_id": batch_id, "company_id": company_id, "file": filename, "lines": len(result.lines),
            "problems": result.problems, "newest_first": result.newest_first})
        return self.batch_view(batch_id)

    def map_batch(self, batch_id: int) -> dict:
        """Map every line that has no mapping yet (or whose model call failed). Safe to run again."""
        batch = self._batch(batch_id)
        company = self._company(batch.company_id)
        mapper = LedgerMapper(self.llm, self.memory, company.id, company.name,
                              self.store.get_ledgers(company.id), batch.bank_ledger)
        counts = {"rule": 0, "model": 0, "none": 0, "asked_ca": 0}
        for ln in self.store.get_lines(batch_id):
            if ln.reviewed_by or ln.source not in ("pending", "none"):
                continue
            m = mapper.map_line(ln.to_statement_line())
            self.store.set_mapping(batch_id, ln.line_no, m.ledger, m.source, m.needs_review, m.reason)
            counts[m.source] += 1
            counts["asked_ca"] += m.ledger is None
            self.audit.append("ai" if m.source == "model" else "system", "line_mapped", {
                "batch_id": batch_id, "line_no": ln.line_no, "ledger": m.ledger, "source": m.source,
                "reason": m.reason, "examples_shown": m.examples,
                "model": getattr(self.llm, "model", None) if m.source == "model" else None})
        if batch.status == "mapping":
            self.store.update_batch(batch_id, status="proposed")
        self.audit.append("system", "batch_mapped", {"batch_id": batch_id, **counts})
        return self.batch_view(batch_id)

    def _line_view(self, ln: BatchLine, by_name: dict[str, Ledger]) -> dict:
        led = by_name.get(ln.ledger or "")
        vtype = None
        if led is not None:
            vtype = "Contra" if led.is_cash_or_bank else ("Payment" if ln.debit > 0 else "Receipt")
        return {
            "line_no": ln.line_no, "date": ln.date.isoformat(), "narration": ln.narration, "reference": ln.reference,
            "drcr": ln.drcr, "debit": _money(ln.debit), "credit": _money(ln.credit), "amount": _money(ln.amount),
            "balance": _money(ln.balance), "ledger": ln.ledger, "proposed_ledger": ln.proposed_ledger,
            "source": ln.source, "needs_review": ln.needs_review, "reason": ln.reason,
            "reviewed_by": ln.reviewed_by, "reviewed_at": ln.reviewed_at, "voucher_type": vtype,
        }

    def batch_view(self, batch_id: int) -> dict:
        batch = self._batch(batch_id)
        lines = self.store.get_lines(batch_id)
        by_name = {led.name: led for led in self.store.get_ledgers(batch.company_id)}
        checks = self._checks(batch, lines)
        return {
            "id": batch.id, "company_id": batch.company_id, "status": batch.status, "bank_ledger": batch.bank_ledger,
            "source_file": batch.source_file, "created_at": batch.created_at, "approved_by": batch.approved_by,
            "approved_at": batch.approved_at, "shadow_result": batch.shadow_result, "live_result": batch.live_result,
            "summary": {
                "lines": len(lines),
                "pending": sum(ln.source == "pending" for ln in lines),
                "by_rule": sum(ln.source == "rule" for ln in lines),
                "by_model": sum(ln.source == "model" for ln in lines),
                "without_ledger": sum(ln.source != "pending" and not ln.ledger for ln in lines),
                "reviewed": sum(bool(ln.reviewed_by) for ln in lines),
                "errors": sum(c.severity == "error" for c in checks),
                "to_review": sum(c.severity == "review" for c in checks),
                "warnings": sum(c.severity == "warning" for c in checks),
            },
            "lines": [self._line_view(ln, by_name) for ln in lines],
            "checks": [asdict(c) for c in checks],
        }

    def review_line(self, batch_id: int, line_no: int, ledger: str, reviewer: str, note: str = "") -> dict:
        """A CA confirms or corrects one line. The decision is also taught to the memory."""
        batch = self._batch(batch_id)
        if batch.status in LOCKED:
            raise WorkflowError(f"batch {batch_id} is {batch.status} and can't be changed", 409)
        reviewer = " ".join((reviewer or "").split())
        if not reviewer:
            raise WorkflowError("the reviewer's name is required")
        if ledger not in {led.name for led in self.store.get_ledgers(batch.company_id)}:
            raise WorkflowError(f"{ledger!r} isn't in the ledger list")
        if ledger == batch.bank_ledger:
            raise WorkflowError("a line can't be booked to its own bank account")
        try:
            line = self.store.get_line(batch_id, line_no)
        except NotFound:
            raise WorkflowError(f"line {line_no} not found in batch {batch_id}", 404) from None
        self.store.set_review(batch_id, line_no, ledger, reviewer)
        rule = self.memory.learn(batch.company_id, line.narration, line.drcr, line.amount, ledger,
                                 line.proposed_ledger, reviewer, note)
        if batch.status == "shadow_posted":  # the shadow company now holds an older version of this batch
            self.store.update_batch(batch_id, status="proposed", shadow_result=None)
        self.audit.append(f"ca:{reviewer}", "line_reviewed", {
            "batch_id": batch_id, "line_no": line_no, "proposed": line.proposed_ledger, "chosen": ledger,
            "source": line.source, "note": note, "rule": asdict(rule)})
        by_name = {led.name: led for led in self.store.get_ledgers(batch.company_id)}
        return {"line": self._line_view(self.store.get_line(batch_id, line_no), by_name), "rule": asdict(rule)}

    def checks(self, batch_id: int) -> list[dict]:
        return [asdict(c) for c in self._checks(self._batch(batch_id))]

    def tally_xml(self, batch_id: int, target: str = "shadow") -> str:
        batch = self._batch(batch_id)
        company = self._company(batch.company_id)
        name = company.shadow_company if target == "shadow" else company.tally_company
        return vouchers_xml(name, self._vouchers(batch))

    def post_shadow(self, batch_id: int, actor: str = "system") -> dict:
        """Post to the shadow company (a copy of the books), so Tally itself checks every voucher first."""
        batch = self._batch(batch_id)
        if batch.status in LOCKED:
            raise WorkflowError(f"batch {batch_id} is {batch.status}", 409)
        errors = [c for c in self._checks(batch) if c.severity == "error"]
        if errors:
            raise WorkflowError("fix these before posting to the shadow company", 409,
                                [f"line {c.line_no}: {c.message}" if c.line_no else c.message for c in errors])
        company = self._company(batch.company_id)
        vouchers = self._vouchers(batch)
        if self.tally is None:
            raise WorkflowError("Tally isn't configured", 503)
        try:
            outcome = self.tally.import_vouchers(company.shadow_company, vouchers)
        except TallyError as e:
            raise WorkflowError(str(e), 503) from None
        verified = outcome.ok and outcome.created == len(vouchers)
        result = {**outcome.as_dict(), "company": company.shadow_company, "vouchers": len(vouchers),
                  "verified": verified, "at": now_utc()}
        self.store.update_batch(batch_id, status="shadow_posted" if verified else "proposed", shadow_result=result)
        self.audit.append(actor, "posted_to_shadow", {"batch_id": batch_id, **result})
        return self.batch_view(batch_id)

    def approve(self, batch_id: int, reviewer: str) -> dict:
        batch = self._batch(batch_id)
        reviewer = " ".join((reviewer or "").split())
        if not reviewer:
            raise WorkflowError("the approver's name is required")
        if batch.status != "shadow_posted":
            raise WorkflowError("post the batch to the shadow company first, and make sure Tally accepted every voucher", 409)
        blocking = [c for c in self._checks(batch) if c.severity in ("error", "review")]
        if blocking:
            raise WorkflowError("these must be fixed or reviewed before approval", 409,
                                [f"line {c.line_no}: {c.message}" if c.line_no else c.message for c in blocking])
        self.store.update_batch(batch_id, status="approved", approved_by=reviewer, approved_at=now_utc())
        self.audit.append(f"ca:{reviewer}", "batch_approved", {"batch_id": batch_id})
        return self.batch_view(batch_id)

    def post_live(self, batch_id: int, reviewer: str, confirm: bool) -> dict:
        """Post an approved batch to the live company. Needs an explicit confirm, and never runs twice."""
        if not confirm:
            raise WorkflowError("posting to the live books needs confirm=true")
        batch = self._batch(batch_id)
        if batch.status != "approved":
            raise WorkflowError("only an approved batch can be posted to the live books", 409)
        company = self._company(batch.company_id)
        vouchers = self._vouchers(batch)
        if self.tally is None:
            raise WorkflowError("Tally isn't configured", 503)
        try:
            outcome = self.tally.import_vouchers(company.tally_company, vouchers)
        except TallyError as e:
            raise WorkflowError(str(e), 503) from None
        done = outcome.ok and outcome.created == len(vouchers)
        result = {**outcome.as_dict(), "company": company.tally_company, "vouchers": len(vouchers), "at": now_utc()}
        # post_failed is locked: re-posting could duplicate the vouchers Tally did accept; check Tally first.
        self.store.update_batch(batch_id, status="posted" if done else "post_failed", live_result=result)
        self.audit.append(f"ca:{reviewer}", "posted_to_live", {"batch_id": batch_id, **result})
        return self.batch_view(batch_id)

    # ---- teaching
    def rules(self, company_id: int) -> list[dict]:
        self._company(company_id)
        return self.memory.rules(company_id)

    def forget_rule(self, company_id: int, key: str, drcr: str, reviewer: str) -> dict:
        self._company(company_id)
        removed = self.memory.forget_rule(company_id, key, drcr)
        if not removed:
            raise WorkflowError("no such rule", 404)
        self.audit.append(f"ca:{reviewer}", "rule_forgotten", {"company_id": company_id, "key": key, "drcr": drcr})
        return {"removed": True}

    def export_finetune(self, company_id: int, bank_ledger: str) -> str:
        company = self._company(company_id)
        return self.memory.export_finetune(company_id, company.name, self.store.get_ledgers(company_id), bank_ledger)

    # ---- the tool-using agent
    def ask(self, company_id: int, question: str) -> dict:
        company = self._company(company_id)
        if self.llm is None:
            raise WorkflowError("no model is configured", 503)
        registry = ToolRegistry(builtin_tools(self.store.get_ledgers(company_id)))
        agent = Agent(self.llm, registry, self.audit, self.tool_examples)
        try:
            result = agent.run(question, context=f"Client: {company.name}")
        except LLMError as e:
            raise WorkflowError(str(e), 503) from None
        return {"answer": result.answer, "finished": result.finished, "proposals": result.proposals,
                "steps": [{"tool": s.tool, "args": s.args, "result": s.result} for s in result.steps]}
