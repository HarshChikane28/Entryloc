"""Audit mode (journal testing): the runs. Load → completeness → classes and parameters → tests → explanations →
working paper, every step written to the activity log. Reading is always read-only; the AI only explains.
"""
from __future__ import annotations

import re

import threading
from datetime import date
from pathlib import Path
from typing import TYPE_CHECKING

from .. import __version__
from ..store import NotFound, now_utc
from ..tables import TableError
from ..tally import TallyError
from . import rules, validation
from .completeness import check_completeness
from .fingerprint import file_sha256, input_fingerprint, results_fingerprint
from .model import ACCOUNT_CLASSES, MAX_FILE_BYTES, MAX_PERIOD_DAYS, JournalFileError
from .presets import JURISDICTIONS, all_presets, preset
from .repo import JtRepo
from .sources import ledger_file
from .sources.guards import ReadOnlyQuickBooks, ReadOnlyTally, ReadOnlyViolation
from .sources.qbo_reader import QboJournalReader
from .sources.tally_reader import TallyJournalReader

if TYPE_CHECKING:  # pragma: no cover
    from ..service import Service

UPLOAD_EXTENSIONS = (".csv", ".txt", ".xlsx", ".xlsm")
OVERRIDE_MIN = 10
EXPLAIN_MAX = 2000


def _who(actor: str) -> str:
    return actor.split(":", 1)[1] if ":" in actor else actor


_BAD_NAME_CHARS = re.compile(r'[\x00-\x1f\x7f<>:"/\\|?*]')


def _safe_name(name: str) -> str:
    """A file name that is legal on every system: folders dropped, characters Windows refuses replaced, trailing dots and
    spaces removed, and a long name shortened from the middle so its extension survives."""
    base = re.split(r"[/\\]", name or "file")[-1]
    clean = _BAD_NAME_CHARS.sub("_", base).rstrip(" .") or "file"
    if len(clean) > 120:
        ext = Path(clean).suffix[:16]
        clean = clean[:120 - len(ext)] + ext
    return clean


class JournalTesting:
    def __init__(self, svc: "Service"):
        self.svc = svc
        self.repo = JtRepo(svc.store)
        self._lock = threading.Lock()
        self._explaining: set[int] = set()

    # ---- helpers
    def _werr(self, message: str, status: int = 400, problems=()):
        from ..service import WorkflowError
        return WorkflowError(message, status, list(problems))

    def _convert(self, e: Exception):
        if isinstance(e, JournalFileError):
            return self._werr(str(e), e.status, e.problems)
        if isinstance(e, TableError):
            return self._werr(str(e), 400)
        if isinstance(e, ReadOnlyViolation):
            return self._werr(str(e), 400)
        if isinstance(e, TallyError):
            return self._werr(str(e), 503)
        return e

    def _run(self, run_id: int) -> dict:
        try:
            return self.repo.get_run(run_id)
        except NotFound:
            raise self._werr(f"audit run {run_id} not found", 404) from None

    def _dir(self, run_id: int) -> Path:
        return self.svc.settings.data_dir / "journal_testing" / f"run-{run_id}"

    def _period(self, start: str, end: str) -> tuple[date, date]:
        try:
            s, e = date.fromisoformat(str(start)), date.fromisoformat(str(end))
        except ValueError:
            raise self._werr("period_start and period_end must be dates like 2026-03-31") from None
        if s > e:
            raise self._werr("the period starts after it ends")
        if (e - s).days + 1 > MAX_PERIOD_DAYS:
            raise self._werr("the period is longer than 10 years; choose a shorter one")
        return s, e

    def _jurisdiction(self, j: str) -> str:
        if j not in JURISDICTIONS:
            raise self._werr(f"jurisdiction must be one of {', '.join(JURISDICTIONS)}")
        return j

    def _audit(self, actor: str, action: str, run_id: int, details: dict | None = None) -> None:
        self.svc.audit.append(actor, action, {"run_id": run_id, **(details or {})})

    def _live_enabled(self, source: str) -> bool:
        return source in self.svc.settings.audit_live

    def sources(self) -> dict:
        return {"file": True, "tally": self._live_enabled("tally"), "quickbooks": self._live_enabled("quickbooks")}

    # ---- catalogue
    def catalogue(self) -> list[dict]:
        return rules.catalogue()

    def presets(self) -> dict:
        return all_presets()

    def preview_file(self, data: bytes, filename: str, date_order: str | None = None, jurisdiction: str = "uk",
                     column_map: dict | None = None) -> dict:
        if date_order not in (None, "", "dmy", "mdy", "ymd"):
            raise self._werr("date order must be dmy, mdy or ymd")
        if column_map is not None and not (isinstance(column_map, dict) and all(
                isinstance(k, str) and isinstance(v, str) for k, v in column_map.items())):
            raise self._werr("the column map must be an object of role: column heading")
        try:
            return ledger_file.preview_gl(data, _safe_name(filename), date_order or None, self._jurisdiction(jurisdiction),
                                          preset(jurisdiction)["timezone"], column_map)
        except (JournalFileError, TableError) as e:
            raise self._convert(e) from None

    # ---- starting runs
    def _create(self, *, company_id: int | None, client_label: str, source: str, source_label: str, tb_source: str,
                start: date, end: date, jurisdiction: str, actor: str, load_meta: dict, files: list[dict],
                is_sample: int = 0, variant: str | None = None, params_extra: dict | None = None) -> int:
        pre = preset(jurisdiction, start, end)
        params = {**rules.default_params(jurisdiction, start, end), **(params_extra or {})}
        params["_load"] = {**load_meta, "currency": pre["currency"], "timezone": pre["timezone"]}
        run_id = self.repo.create_run(
            company_id=company_id, client_label=client_label, source=source, source_label=source_label,
            tb_source=tb_source, period_start=start.isoformat(), period_end=end.isoformat(), jurisdiction=jurisdiction,
            params=params, status="loading", progress={"done": 0, "total": 0, "label": "Starting"},
            rules_version=rules.RULES_VERSION, engine_version=__version__, is_sample=is_sample, sample_variant=variant,
            files=files, created_by=_who(actor))
        self._audit(actor, "jt_run_created", run_id, {
            "source": source, "source_label": source_label, "client_label": client_label, "company_id": company_id,
            "period_start": start.isoformat(), "period_end": end.isoformat(), "jurisdiction": jurisdiction,
            "files": [{k: f[k] for k in ("name", "sha256", "bytes")} for f in files], "sample": bool(is_sample),
            "rules_version": rules.RULES_VERSION})
        return run_id

    def _save_files(self, run_id: int, items: list[tuple[str, str, bytes]]) -> list[dict]:
        d = self._dir(run_id)
        d.mkdir(parents=True, exist_ok=True)
        files = []
        for role, name, data in items:
            stored = f"{role}-{_safe_name(name)}"
            (d / stored).write_bytes(data)
            files.append({"role": role, "name": _safe_name(name), "stored": stored, "sha256": file_sha256(data), "bytes": len(data)})
        return files

    def _check_upload(self, name: str, data: bytes, what: str) -> None:
        if Path(name or "").suffix.lower() not in UPLOAD_EXTENSIONS:
            ext = Path(name or "").suffix.lower() or "(none)"
            hint = {".xls": "save the file as .xlsx or .csv", ".pdf": "export the ledger to Excel or CSV"}.get(ext, "use .csv or .xlsx")
            raise self._werr(f"the {what} file type {ext} isn't supported; {hint}")
        if len(data) > MAX_FILE_BYTES:
            raise self._werr(f"the {what} file is larger than 100 MB; split it by period", 413)
        if not data.strip():
            raise self._werr(f"the {what} file is empty")

    def start_from_files(self, company_id: int | None, client_label: str | None, period_start: str, period_end: str,
                         jurisdiction: str, gl: tuple[str, bytes], tb: tuple[str, bytes] | None, column_map: dict | None,
                         date_order: str | None, allow_duplicate: bool, actor: str) -> dict:
        start, end = self._period(period_start, period_end)
        self._jurisdiction(jurisdiction)
        if date_order not in (None, "", "dmy", "mdy", "ymd"):
            raise self._werr("date order must be dmy, mdy or ymd")
        if column_map is not None and not (isinstance(column_map, dict) and all(isinstance(k, str) and isinstance(v, str)
                                                                                 for k, v in column_map.items())):
            raise self._werr("the column map must be an object of role: column heading")
        company = self.svc._company(company_id) if company_id else None
        label = (company.name if company else (client_label or "").strip())
        if not label:
            raise self._werr("name the client (or choose one)")
        self._check_upload(gl[0], gl[1], "general ledger")
        if tb is not None:
            self._check_upload(tb[0], tb[1], "trial balance")
        try:
            ledger_file.refuse_wrong_file(gl[1], _safe_name(gl[0]), column_map or None)
        except (JournalFileError, TableError) as e:
            raise self._convert(e) from None
        hashes = [file_sha256(gl[1])] + ([file_sha256(tb[1])] if tb else [])
        dup = self.repo.find_duplicate(company_id, None, hashes, label)
        if dup and not allow_duplicate:
            raise self._werr(f"These files were already loaded as run {dup}", 409,
                             ["Open that run, or load the files again as a new run."])
        meta = {"column_map": column_map or {}, "date_order": date_order or None}
        if dup:
            meta["duplicate_of"] = dup
        items = [("gl", gl[0], gl[1])] + ([("tb", tb[0], tb[1])] if tb else [])
        run_id = self._create(company_id=company_id, client_label=label, source="file",
                              source_label="files " + ", ".join(_safe_name(n) for _, n, _ in items),
                              tb_source="file" if tb else "none", start=start, end=end, jurisdiction=jurisdiction,
                              actor=actor, load_meta=meta, files=[])
        self.repo.update_run(run_id, files=self._save_files(run_id, items))
        return self.view(run_id)

    def start_from_books(self, company_id: int, source: str, period_start: str, period_end: str, jurisdiction: str,
                         actor: str, tb_file: tuple[str, bytes] | None = None) -> dict:
        if source not in ("tally", "quickbooks"):
            raise self._werr("source must be tally or quickbooks")
        start, end = self._period(period_start, period_end)
        self._jurisdiction(jurisdiction)
        company = self.svc._company(company_id)
        if company.software != source:
            raise self._werr(f"This client keeps its books in {'TallyPrime' if company.software == 'tally' else 'QuickBooks'}, "
                             f"not {'TallyPrime' if source == 'tally' else 'QuickBooks'}.", 409)
        if not self._live_enabled(source):
            raise self._werr(f"Reading {'TallyPrime' if source == 'tally' else 'QuickBooks'} directly isn't switched on yet "
                             "(it is enabled after its read-only probe passes). Upload the general ledger and trial "
                             "balance as files instead.", 409)
        if tb_file is not None:
            self._check_upload(tb_file[0], tb_file[1], "trial balance")
        tz = preset(jurisdiction)["timezone"]
        try:
            if source == "tally":
                if self.svc.tally is None:
                    raise self._werr("Tally isn't configured", 503)
                self.svc._require_loaded(company.tally_company)
                TallyJournalReader(ReadOnlyTally(self.svc.tally), company.tally_company, start, end, tz).check_single_year()
                label = f"TallyPrime company '{company.tally_company}'"
            else:
                client = self.svc._qb(company)
                self.svc._qb_call(QboJournalReader(ReadOnlyQuickBooks(client), start, end, tz).check_single_year)
                label = f"QuickBooks company {company.quickbooks_realm}"
        except (JournalFileError, TallyError) as e:
            raise self._convert(e) from None
        items = [("tb", tb_file[0], tb_file[1])] if tb_file else []
        run_id = self._create(company_id=company_id, client_label=company.name, source=source, source_label=label,
                              tb_source="file" if tb_file else source, start=start, end=end, jurisdiction=jurisdiction,
                              actor=actor, load_meta={}, files=[])
        if items:
            self.repo.update_run(run_id, files=self._save_files(run_id, items))
        return self.view(run_id)

    def start_sample(self, variant: str, actor: str) -> dict:
        if variant not in validation.VARIANTS:
            raise self._werr(f"variant must be one of {', '.join(validation.VARIANTS)}")
        gl_name, gl, tb_name, tb = validation.sample_files(variant)
        start, end = validation.sample_period()
        run_id = self._create(company_id=None, client_label=validation.CLIENT_LABEL, source="sample",
                              source_label=f"Synthetic validation pack, {variant} variant ({gl_name}, {tb_name})",
                              tb_source="file", start=start, end=end, jurisdiction="uk", actor=actor,
                              load_meta={"column_map": {}, "date_order": None}, files=[], is_sample=1, variant=variant,
                              params_extra=validation.sample_params())
        self.repo.update_run(run_id, files=self._save_files(run_id, [("gl", gl_name, gl), ("tb", tb_name, tb)]))
        self.load(run_id)
        run = self._run(run_id)
        self._audit(actor, "jt_sample_loaded", run_id, {"variant": variant, "completeness": run["completeness_status"]})
        if run["status"] == "loaded":
            if variant == "unbalanced":
                self.run_tests(run_id, actor, override_reason="validation pack variant: unbalanced")
            elif run["completeness_status"] == "complete":
                self.run_tests(run_id, actor)
        return self.view(run_id)

    # ---- loading
    def mark_stale(self) -> None:
        """Called at startup: a run that was loading when Entryloc closed can't finish, and a half-done explain job stops."""
        for run_id in self.repo.stale_loading():
            self.repo.update_run(run_id, status="failed", error="Entryloc was closed while loading; start the run again")
            self.svc.audit.append("system", "jt_load_failed", {"run_id": run_id, "error": "Entryloc was closed while loading"})
        for run_id in self.repo.stale_explaining():
            self.repo.update_run(run_id, explain_status="idle")

    def _progress(self, run_id: int):
        def cb(done: int, total: int, label: str) -> None:
            self.repo.update_run(run_id, progress={"done": done, "total": total, "label": label})
        return cb

    def _read(self, run: dict):
        meta = run["params"].get("_load", {})
        start, end = date.fromisoformat(run["period_start"]), date.fromisoformat(run["period_end"])
        tz, currency = meta.get("timezone", "UTC"), meta.get("currency", "")
        d = self._dir(run["id"])
        roles = {f["role"]: f for f in run["files"]}

        def blob(role: str):
            f = roles.get(role)
            return None if f is None else (f["name"], (d / f["stored"]).read_bytes())
        progress = self._progress(run["id"])
        if run["source"] in ("file", "sample"):
            gl, tb = blob("gl"), blob("tb")
            ds = ledger_file.load_dataset_from_files(
                gl[1], gl[0], tb[1] if tb else None, tb[0] if tb else None, period_start=start, period_end=end,
                jurisdiction=run["jurisdiction"], tz=tz, currency=currency, column_map=meta.get("column_map") or None,
                date_order=meta.get("date_order"), source=run["source"], source_label=run["source_label"])
            progress(1, 1, "Read the files")
            return ds
        company = self.svc._company(run["company_id"])
        if run["source"] == "tally":
            tb = blob("tb")
            reader = TallyJournalReader(ReadOnlyTally(self.svc.tally), company.tally_company, start, end, tz, currency, progress)
            return reader.read((tb[1], tb[0]) if tb else None)
        reader = QboJournalReader(ReadOnlyQuickBooks(self.svc._qb(company)), start, end, tz, currency, progress)
        return reader.read()

    def load(self, run_id: int) -> None:
        """Read the books and check completeness. Runs in the background; progress is polled from the run."""
        run = self._run(run_id)
        try:
            ds = self._read(run)
            if run["params"].get("_load", {}).get("duplicate_of"):
                ds.load_problems.insert(0, f"Loaded again on purpose: the same files were already loaded as run "
                                           f"{run['params']['_load']['duplicate_of']}.")
            comp = check_completeness(ds)
            fp = input_fingerprint(ds)
            self.repo.save_dataset(run_id, ds, comp)
            counts = {"journals": len(ds.journals), "lines": sum(len(j.lines) for j in ds.journals), "accounts": len(ds.accounts),
                      "outside_period": ds.outside_period, "excluded_flagged": comp.excluded_flagged,
                      "rejected_rows": ds.rejected_total}
            self.repo.update_run(
                run_id, status="loaded", capabilities=ds.capabilities, load_problems=ds.load_problems,
                rejected_rows=ds.rejected_rows, counts=counts, completeness=comp.summary(), completeness_status=comp.status,
                input_fingerprint=fp, progress={"done": 1, "total": 1, "label": "Loaded"}, error=None)
            self._audit("system", "jt_data_loaded", run_id, {"counts": counts, "capabilities": ds.capabilities,
                                                             "input_fingerprint": fp, "problems": len(ds.load_problems)})
            self._audit("system", "jt_completeness", run_id, {"summary": comp.summary()})
        except Exception as e:  # recorded on the run and in the activity log
            text = str(self._convert(e) if isinstance(e, (JournalFileError, TableError, TallyError, ReadOnlyViolation)) else e)
            try:
                from ..service import WorkflowError
                if isinstance(e, WorkflowError):
                    text = e.message
            except ImportError:  # pragma: no cover
                pass
            text = text or type(e).__name__
            self.repo.update_run(run_id, status="failed", error=text[:1000])
            self._audit("system", "jt_load_failed", run_id, {"error": text[:1000]})

    # ---- classes, parameters
    def _editable(self, run: dict) -> None:
        if run["status"] not in ("loaded", "tested"):
            raise self._werr(f"This run is {run['status']}; wait for it to finish loading." if run["status"] == "loading"
                             else "This run failed to load; start a new run.", 409)
        if run["id"] in self._explaining or run["explain_status"] == "running":
            raise self._werr("The AI is explaining this run's exceptions; wait for it to finish.", 409)

    def accounts(self, run_id: int) -> list[dict]:
        self._run(run_id)
        return self.repo.accounts(run_id)

    def set_classes(self, run_id: int, classes: dict, actor: str) -> list[dict]:
        run = self._run(run_id)
        self._editable(run)
        if not isinstance(classes, dict) or not classes:
            raise self._werr("send at least one account class change")
        current = {a["key"]: a for a in self.repo.accounts(run_id)}
        changes: dict[str, dict] = {}
        for key, cls in classes.items():
            if key not in current:
                raise self._werr(f"account {key!r} isn't in this run", 400)
            if cls not in ACCOUNT_CLASSES:
                raise self._werr(f"{cls!r} isn't an account class; use one of: {', '.join(ACCOUNT_CLASSES)}")
            if current[key]["cls"] != cls or current[key]["cls_source"] != "user":
                changes[key] = {"from": current[key]["cls"], "to": cls}
        if changes:
            self.repo.set_classes(run_id, {k: v["to"] for k, v in changes.items()})
            self._audit(actor, "jt_classes_changed", run_id, {"changes": changes})
            self._results_now_stale(run, actor, "account classes changed")
        return self.repo.accounts(run_id)

    def _results_now_stale(self, run: dict, actor: str, why: str) -> None:
        """Tests that were run on other parameters or classes no longer describe the books as set up now: the run goes
        back to ready-to-test. The old results stay visible, labelled stale, together with the parameters they used
        (kept in params['_tested']); running the tests again replaces them."""
        if run["status"] != "tested":
            return
        self.repo.update_run(run["id"], status="loaded")
        self._audit(actor, "jt_results_stale", run["id"], {"reason": why, "results_fingerprint": run["results_fingerprint"]})

    def _test_params(self, run: dict) -> dict:
        return {k: v for k, v in run["params"].items() if not k.startswith("_")}

    def set_params(self, run_id: int, params: dict, actor: str) -> dict:
        run = self._run(run_id)
        self._editable(run)
        try:
            before = self._test_params(run)
            after = rules.validate_params(params, before)
        except JournalFileError as e:
            raise self._convert(e) from None
        if after != before:
            private = {k: v for k, v in run["params"].items() if k.startswith("_")}
            self.repo.update_run(run_id, params={**after, **private})
            self._audit(actor, "jt_params_changed", run_id, {"before": {k: before[k] for k in after if before.get(k) != after[k]},
                                                             "after": {k: after[k] for k in after if before.get(k) != after[k]}})
            self._results_now_stale(run, actor, "parameters changed")
        return self.view(run_id)

    # ---- the tests
    def _completeness_basis(self, run_id: int, run: dict) -> dict:
        diffs = {r["account"]: r["diff"] for r in self.repo.completeness_rows(run_id) if not r["ties"]}
        c = run["completeness"]
        return {"status": run["completeness_status"], "differences": dict(sorted(diffs.items())),
                "journals_unbalanced": c.get("journals_unbalanced", 0), "rejected_rows": c.get("rejected_rows", 0),
                "tolerance": c.get("tolerance", "0.00")}

    def run_tests(self, run_id: int, actor: str, override_reason: str | None = None) -> dict:
        run = self._run(run_id)
        self._editable(run)
        reason = " ".join((override_reason or "").split())
        used_override = False
        if run["completeness_status"] != "complete":
            if len(reason) < OVERRIDE_MIN:
                raise self._werr("The books haven't been shown complete, so the tests are blocked.", 409,
                                 run["completeness"].get("reasons", []) +
                                 [f"To run them anyway, give a reason of at least {OVERRIDE_MIN} characters."])
            used_override = True
        ds = self.repo.load_dataset(run_id)
        params = self._test_params(run)
        results = rules.run_tests(ds, params)
        self.repo.save_results(run_id, results)
        classes = {k: a.cls for k, a in ds.accounts.items()}
        fp = results_fingerprint(
            rules.RULES_VERSION, params, classes, self._completeness_basis(run_id, run),
            [{"id": r.id, "status": r.status, "population_count": r.population_count,
              "population_value": f"{r.population_value:.2f}",
              "exceptions": [(e.journal_key or e.subject, e.facts) for e in r.exceptions]} for r in results])
        now = now_utc()
        fields = {"status": "tested", "results_fingerprint": fp, "tested_at": now, "tested_by": _who(actor)}
        if used_override:
            fields.update(override_reason=reason, override_by=_who(actor), override_at=now)
            self._audit(actor, "jt_completeness_override", run_id, {
                "reason": reason, "completeness_status": run["completeness_status"],
                "completeness_reasons": run["completeness"].get("reasons", [])})
        private = {k: v for k, v in run["params"].items() if k.startswith("_") and k != "_tested"}
        fields["params"] = {**params, **private, "_tested": params}
        self.repo.update_run(run_id, **fields)
        self._audit(actor, "jt_tests_run", run_id, {
            "results_fingerprint": fp, "rules_version": rules.RULES_VERSION, "params": params,
            "tests": {r.id: {"status": r.status, "population": r.population_count, "exceptions": r.exception_count,
                             "exception_value": f"{r.exception_value:.2f}"} for r in results}})
        return self.view(run_id)

    # ---- looking at results
    def explain_counts(self, run_id: int) -> dict:
        flagged = self.repo.flagged_tests(run_id)
        expl = self.repo.explanations(run_id)
        done = withheld = pending = stale = 0
        for key, ids in flagged.items():
            e = expl.get(key)
            if e is None or e["status"] == "pending":
                pending += 1
            elif e["tests_signature"] != ",".join(ids):
                stale += 1
                pending += 1
            elif e["status"] == "done":
                done += 1
            else:
                withheld += 1
        return {"done": done, "withheld": withheld, "pending": pending, "stale": stale}

    @staticmethod
    def _gap_text(facts: dict) -> str:
        if "from" in facts:
            return (f"The numbers {facts['from']} to {facts['to']} are not used in the {facts['series']} series "
                    f"({facts['missing']} missing), although numbers on either side are. Look for deleted, voided or "
                    "unrecorded documents, or a numbering restart.")
        return f"The {facts.get('series', 'series')} numbering has {facts.get('missing', 'many')} unused numbers between its lowest and highest."

    def exceptions(self, run_id: int, test_id: str | None = None, offset: int = 0, limit: int = 200) -> dict:
        run = self._run(run_id)
        if test_id is not None and test_id not in rules.BY_ID:
            raise self._werr(f"unknown test {test_id!r}", 404)
        offset, limit = max(0, int(offset)), min(max(1, int(limit)), 1000)
        total, rows = self.repo.exceptions(run_id, test_id, offset, limit)
        expl = self.repo.explanations(run_id)
        flagged = self.repo.flagged_tests(run_id)
        out = []
        for r in rows:
            if r["jkey"] is None:
                explanation = {"status": "done", "reason": self._gap_text(r["facts"]), "evidence": "", "problem": "",
                               "stale": False, "source": "code"}
            else:
                e = expl.get(r["jkey"])
                sig = ",".join(flagged.get(r["jkey"], []))
                if e is None:
                    explanation = {"status": "pending", "reason": "", "evidence": "", "problem": "", "stale": False}
                else:
                    stale = e["tests_signature"] != sig
                    explanation = {"status": "pending" if stale else e["status"], "reason": "" if stale else e["reason"],
                                   "evidence": "" if stale else e["evidence"], "problem": e["problem"] if not stale else "",
                                   "stale": stale}
                    if e["status"] == "withheld" and not stale:
                        explanation["reason"] = explanation["evidence"] = ""
            out.append({"test_id": r["test_id"], "journal_key": r["jkey"], "subject": r["subject"], "number": r["number"],
                        "jtype": r["jtype"], "posting_date": r["posting_date"], "entry_date": r["entry_date"],
                        "entered_by": r["entered_by"], "narration": r["narration"], "value": r["value"], "facts": r["facts"],
                        "explanation": explanation})
        return {"total": total, "rows": out,
                "results_stale": run["status"] == "loaded" and bool(run["results_fingerprint"])}

    def journal(self, run_id: int, jkey: str) -> dict:
        self._run(run_id)
        j = self.repo.journal(run_id, jkey)
        if j is None:
            raise self._werr("journal not found in this run", 404)
        flagged = self.repo.flagged_tests(run_id).get(jkey, [])
        j["flagged_by"] = [{"test_id": t, "name": rules.BY_ID[t].name, "definition": rules.BY_ID[t].definition} for t in flagged]
        return j

    def completeness(self, run_id: int) -> dict:
        run = self._run(run_id)
        return {"summary": {**run["completeness"], "status": run["completeness_status"]},
                "accounts": self.repo.completeness_rows(run_id)}

    # ---- the view of a run
    def view(self, run_id: int) -> dict:
        run = self._run(run_id)
        results = {r["test_id"]: r for r in self.repo.results(run_id)}
        tests = []
        for t in rules.TESTS:
            r = results.get(t.id)
            tests.append({"id": t.id, "name": t.name, "status": r["status"] if r else "not_run",
                          "reason": r["reason"] if r else "", "basis": r["basis"] if r else "",
                          "population_count": r["population_count"] if r else None,
                          "population_value": r["population_value"] if r else None,
                          "exception_count": r["exception_count"] if r else None,
                          "exception_value": r["exception_value"] if r else None})
        c = run["completeness"]
        counts = {k: run["counts"].get(k, 0) for k in ("journals", "lines", "accounts", "outside_period", "excluded_flagged",
                                                       "rejected_rows")}
        override = None
        if run["override_reason"]:
            override = {"reason": run["override_reason"], "by": run["override_by"], "at": run["override_at"]}
        explain = {"status": run["explain_status"], **self.explain_counts(run_id), **{
            k: v for k, v in run["explain_progress"].items() if k in ("limit", "attempted", "message")}}
        return {
            "id": run["id"], "company_id": run["company_id"], "client_label": run["client_label"], "source": run["source"],
            "source_label": run["source_label"], "period_start": run["period_start"], "period_end": run["period_end"],
            "jurisdiction": run["jurisdiction"], "status": run["status"],
            "progress": {"done": run["progress"].get("done", 0), "total": run["progress"].get("total", 0),
                         "label": run["progress"].get("label", "")},
            "capabilities": run["capabilities"], "counts": counts, "load_problems": run["load_problems"],
            "rejected_rows": run["rejected_rows"],
            "completeness": {"status": run["completeness_status"], "reasons": c.get("reasons", []),
                             "accounts_total": c.get("accounts_total", 0), "accounts_differ": c.get("accounts_differ", 0),
                             "total_abs_diff": c.get("total_abs_diff", "0.00"), "debit_total": c.get("debit_total"),
                             "credit_total": c.get("credit_total"), "journals_unbalanced": c.get("journals_unbalanced", 0)},
            "override": override, "params": self._test_params(run),
            "tested_params": run["params"].get("_tested"),
            "results_stale": run["status"] == "loaded" and bool(run["results_fingerprint"]),
            "currency": (run["params"].get("_load") or {}).get("currency", ""), "tests": tests, "explain": explain,
            "input_fingerprint": run["input_fingerprint"], "results_fingerprint": run["results_fingerprint"],
            "rules_version": run["rules_version"], "engine_version": run["engine_version"], "is_sample": run["is_sample"],
            "sample_variant": run["sample_variant"], "files": [{k: f.get(k) for k in ("role", "name", "sha256", "bytes")} for f in run["files"]],
            "error": run["error"], "created_by": run["created_by"], "created_at": run["created_at"],
            "tested_at": run["tested_at"], "tested_by": run["tested_by"]}

    def list_runs(self, company_id: int | None = None) -> list[dict]:
        return [{"id": r["id"], "client_label": r["client_label"], "source": r["source"], "period_start": r["period_start"],
                 "period_end": r["period_end"], "status": r["status"], "completeness_status": r["completeness_status"],
                 "is_sample": r["is_sample"], "created_at": r["created_at"], "created_by": r["created_by"]}
                for r in self.repo.list_runs(company_id)]

    # ---- sample validation
    def validation(self, run_id: int) -> dict:
        run = self._run(run_id)
        if not run["is_sample"] or not run["sample_variant"]:
            raise self._werr("Only sample runs can be checked against expected results.", 404)
        diffs = {r["account"]: r["diff"] for r in self.repo.completeness_rows(run_id) if not r["ties"]}
        tests = None
        if run["status"] == "tested":
            total, rows = self.repo.exceptions(run_id, None, 0, None)
            by_test: dict[str, list] = {}
            for r in rows:
                by_test.setdefault(r["test_id"], []).append({"number": r["number"] or "", "subject": r["subject"],
                                                            "journal_key": r["jkey"], "facts": r["facts"]})
            tests = {t["test_id"]: {"status": t["status"], "population_count": t["population_count"],
                                    "exceptions": by_test.get(t["test_id"], [])} for t in self.repo.results(run_id)}
        comp = {"status": run["completeness_status"], "journals_unbalanced": run["completeness"].get("journals_unbalanced", 0),
                "reasons": run["completeness"].get("reasons", [])}
        out = dict(validation.check_run(run["sample_variant"], comp, diffs, run["counts"], tests))
        out["results_stale"] = run["status"] == "loaded" and bool(run["results_fingerprint"])
        return out

    # ---- explanations and the working paper (see explain.py and workpaper.py)
    def start_explain(self, run_id: int, actor: str, limit: int = 300) -> dict:
        run = self._run(run_id)
        if not isinstance(limit, int) or isinstance(limit, bool) or not 1 <= limit <= EXPLAIN_MAX:
            raise self._werr(f"limit must be a whole number from 1 to {EXPLAIN_MAX}")
        if run["status"] != "tested":
            raise self._werr("Run the tests first; there is nothing to explain yet.", 409)
        if self.svc.llm is None:
            raise self._werr("No AI model is configured. Results and the working paper are complete without explanations.", 503)
        with self._lock:
            if run_id in self._explaining or run["explain_status"] == "running":
                raise self._werr("The AI is already explaining this run.", 409)
            self._explaining.add(run_id)
        self.repo.update_run(run_id, explain_status="running", explain_progress={"limit": limit, "attempted": 0})
        return {"started": True, "limit": limit}

    def explain(self, run_id: int, limit: int, actor: str) -> None:
        """The background job (see explain.py). Always clears the 'running' mark, whatever happens."""
        from .explain import run_explain_job
        try:
            run_explain_job(self, run_id, limit, actor)
        except Exception as e:  # never leave the run stuck on 'running'
            self.repo.update_run(run_id, explain_status="failed", explain_progress={"message": str(e)[:300]})
            self.svc.audit.append("system", "jt_explain_failed", {"run_id": run_id, "error": str(e)[:300]})
        finally:
            with self._lock:
                self._explaining.discard(run_id)

    def workpaper(self, run_id: int, actor: str) -> bytes:
        from .workpaper import build_workpaper
        run = self._run(run_id)
        if run["status"] not in ("loaded", "tested"):
            raise self._werr("The run isn't loaded yet.", 409)
        data = build_workpaper(self, run_id)
        self._audit(actor, "jt_workpaper_exported", run_id, {"sha256": file_sha256(data),
                                                             "results_fingerprint": run["results_fingerprint"]})
        return data

    def workpaper_filename(self, run_id: int) -> str:
        run = self._run(run_id)
        client = "".join(ch if (ch.isascii() and ch.isalnum()) else "-" for ch in run["client_label"]).strip("-")[:40] or "client"
        return f"entryloc-journal-testing-{client}-{run['period_end']}-run{run_id}.xlsx"

    def workpaper_download_name(self, run_id: int) -> str:
        """The file name the user sees: the client's own name (any script), with the ASCII name as a fallback."""
        run = self._run(run_id)
        shown = "".join(ch for ch in run["client_label"] if ch.isprintable() and ch not in '\\/:*?"<>|;,\'').strip(" .-")[:40]
        return f"entryloc-journal-testing-{shown or 'client'}-{run['period_end']}-run{run_id}.xlsx"
