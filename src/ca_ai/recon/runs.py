"""GST/VAT reconciliation: the runs. Load → match (all in code) → people confirm or reject probable matches → the model
explains → report. Every step is written to the activity log. Nothing here writes to a client's books, sends anything to a
supplier, the GST portal or HMRC: a reconciliation is a report."""
from __future__ import annotations

import hashlib
import json
import threading
from datetime import date
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import TYPE_CHECKING

from .. import __version__
from ..audit import _canonical
from ..journals.fingerprint import file_sha256
from ..journals.model import MAX_FILE_BYTES, MAX_PERIOD_DAYS, JournalFileError
from ..journals.presets import preset
from ..journals.runs import _safe_name
from ..journals.sources import ledger_file
from ..journals.sources.guards import ReadOnlyQuickBooks, ReadOnlyTally, ReadOnlyViolation
from ..journals.sources.qbo_reader import QboJournalReader
from ..store import NotFound, now_utc
from ..tables import TableError
from ..tally import TallyError
from . import RECON_VERSION, gst_match, gstr2b, purchase_register, uk_vat
from .explain import supplier_note
from .gst_match import BUCKET_MEANING, GstDoc
from .repo import ReconRepo

if TYPE_CHECKING:  # pragma: no cover
    from ..service import Service

UPLOAD_EXTENSIONS = (".csv", ".txt", ".xlsx", ".xlsm")
BOX_EXTENSIONS = (".csv", ".json")
EXPLAIN_MAX = 2000
SAMPLE_DIR = Path(__file__).resolve().parents[1] / "samples" / "reconciliation"
SAMPLE_FILES = {"gst": ("riverside_gstr2b_032026_SYNTHETIC.json", "riverside_purchase_register_032026_SYNTHETIC.xlsx"),
                "vat": ("northgate_vat_q4_gl_SYNTHETIC.csv", "northgate_vat_q4_boxes_SYNTHETIC.csv")}
SAMPLE_CLIENT = {"gst": "Riverside Components Pvt Ltd (sample)", "vat": "Northgate Trading Ltd (sample)"}
VAT_BUCKETS = ("BOX", "SETTLEMENT", "UNCLASSIFIED", "NO_VAT")
DECISIONS = ("confirm", "reject")


def _who(actor: str) -> str:
    return actor.split(":", 1)[1] if ":" in actor else actor




def _tol(value, default: str = "1.00") -> Decimal:
    try:
        t = Decimal(str(default if value in (None, "") else value))
    except (InvalidOperation, ValueError):
        raise ValueError("the tolerance must be a number from 0 to 10") from None
    if not t.is_finite() or not Decimal("0") <= t <= Decimal("10"):
        raise ValueError("the tolerance must be a number from 0 to 10")
    return t.quantize(Decimal("0.01"))


def _sha(obj) -> str:
    return hashlib.sha256(_canonical(obj).encode("utf-8")).hexdigest()


class Reconciliation:
    def __init__(self, svc: "Service"):
        self.svc = svc
        self.repo = ReconRepo(svc.store)
        self._lock = threading.Lock()
        self._explaining: set[int] = set()

    # ---- helpers
    def _werr(self, message: str, status: int = 400, problems=()):
        from ..service import WorkflowError
        return WorkflowError(message, status, list(problems))

    def _convert(self, e: Exception):
        if isinstance(e, JournalFileError):
            return self._werr(str(e), e.status, e.problems)
        if isinstance(e, (TableError, ReadOnlyViolation, gstr2b.Gstr2bError, uk_vat.VatError)):
            return self._werr(str(e), 400)
        if isinstance(e, TallyError):
            return self._werr(str(e), 503)
        return e

    def _run(self, run_id: int) -> dict:
        try:
            return self.repo.get_run(run_id)
        except NotFound:
            raise self._werr(f"reconciliation {run_id} not found", 404) from None

    def _dir(self, run_id: int) -> Path:
        return self.svc.settings.data_dir / "reconciliations" / f"run-{run_id}"

    def _audit(self, actor: str, action: str, run_id: int, details: dict | None = None) -> None:
        self.svc.audit.append(actor, action, {"run_id": run_id, **(details or {})})

    def _live_enabled(self, source: str) -> bool:
        return source in self.svc.settings.audit_live

    def sources(self) -> dict:
        return {"file": True, "tally": self._live_enabled("tally"), "quickbooks": self._live_enabled("quickbooks")}

    def _check_upload(self, name: str, data: bytes, what: str, extensions=UPLOAD_EXTENSIONS) -> None:
        ext = Path(name or "").suffix.lower()
        if ext not in extensions:
            raise self._werr(f"the {what} file type {ext or '(none)'} isn't supported; use {' or '.join(extensions[:2])}")
        if len(data) > MAX_FILE_BYTES:
            raise self._werr(f"the {what} file is larger than 100 MB; split it by period", 413)
        if not data.strip():
            raise self._werr(f"the {what} file is empty")

    def _save(self, run_id: int, items: list[tuple[str, str, bytes]]) -> list[dict]:
        d = self._dir(run_id)
        d.mkdir(parents=True, exist_ok=True)
        out = []
        for role, name, data in items:
            stored = f"{role}-{_safe_name(name)}"
            (d / stored).write_bytes(data)
            out.append({"role": role, "kind": "file", "name": _safe_name(name), "stored": stored, "sha256": file_sha256(data),
                        "bytes": len(data)})
        return out

    def _duplicate(self, company_id, label: str, kind: str, shas: list[str]) -> int | None:
        for r in self.repo.list_runs(company_id, kind):
            if (r["client_label"] == label and not r["is_sample"] and r["status"] != "failed"
                    and sorted(s["sha256"] for s in r["sources"] if s.get("sha256")) == sorted(shas)):
                return r["id"]
        return None

    def _create(self, **f) -> int:
        return self.repo.create_run(engine_version=__version__, recon_version=RECON_VERSION, created_by=_who(f.pop("actor")),
                                    status="loading", progress={"done": 0, "total": 1, "label": "Starting"}, **f)

    def _created(self, run_id: int, actor: str, label: str, kind: str, sources: list[dict], params: dict) -> None:
        self._audit(actor, "recon_run_created", run_id, {
            "kind": kind, "client_label": label, "params": params, "recon_version": RECON_VERSION,
            "sources": [{k: s.get(k) for k in ("role", "kind", "name", "sha256", "bytes")} for s in sources]})

    def _company_arg(self, company_id):
        if company_id is None or company_id == 0:
            return None
        if not isinstance(company_id, int) or not 0 < company_id < 2 ** 63:
            raise self._werr("That client doesn't exist.", 404)
        return self.svc._company(company_id)

    # ---- starting a GST run
    def start_gst(self, *, company_id: int | None, client_label: str | None, gstr2b_file: tuple[str, bytes],
                  books_source: str, books_file: tuple[str, bytes] | None, books_from: str | None, books_to: str | None,
                  tolerance, allow_duplicate: bool, actor: str) -> dict:
        try:
            tol = _tol(tolerance)
        except ValueError as e:
            raise self._werr(str(e)) from None
        if books_source not in ("tally", "file"):
            raise self._werr("books_source must be tally or file")
        company = self._company_arg(company_id)
        label = company.name if company else (client_label or "").strip()
        if not label:
            raise self._werr("name the client (or choose one)")
        self._check_upload(gstr2b_file[0], gstr2b_file[1], "GSTR-2B", (".json", ".xlsx", ".xlsm"))
        try:
            two = gstr2b.read(gstr2b_file[1], gstr2b_file[0])
        except (gstr2b.Gstr2bError, ValueError) as e:
            raise self._werr(str(e)) from None
        if two.period_end is None and not (books_from and books_to):
            raise self._werr("The GSTR-2B has no return period (rtnprd), so the books date range can't be chosen from it. "
                             "Give books_from and books_to.")
        try:
            start = date.fromisoformat(books_from) if books_from else date(int(two.period[2:]), int(two.period[:2]), 1)
            end = date.fromisoformat(books_to) if books_to else two.period_end
        except (ValueError, TypeError):
            raise self._werr("books_from and books_to must be dates like 2026-03-31") from None
        if start > end:
            raise self._werr("the books range starts after it ends")
        if (end - start).days + 1 > MAX_PERIOD_DAYS:
            raise self._werr("the books range is longer than 10 years; choose a shorter one")
        items = [("gstr2b", gstr2b_file[0], gstr2b_file[1])]
        if books_source == "tally":
            if company is None or company.software != "tally":
                raise self._werr("This client's books aren't in TallyPrime. Upload the purchase register instead.", 409)
            if not self._live_enabled("tally"):
                raise self._werr("Reading TallyPrime directly isn't switched on yet (it is enabled after its read-only probe "
                                 "passes). Upload the purchase register as a file instead.", 409)
            if self.svc.tally is None:
                raise self._werr("Tally isn't configured", 503)
            self.svc._require_loaded(company.tally_company)
        else:
            if books_file is None:
                raise self._werr("upload the purchase register (books_file)")
            self._check_upload(books_file[0], books_file[1], "purchase register")
            try:
                purchase_register.read_register(books_file[1], _safe_name(books_file[0]))
            except (JournalFileError, TableError) as e:
                raise self._convert(e) from None
            items.append(("register", books_file[0], books_file[1]))
        dup = None
        if books_source == "file":
            dup = self._duplicate(company_id, label, "gst_2b", [file_sha256(d) for _, _, d in items])
            if dup and not allow_duplicate:
                raise self._werr(f"These files were already reconciled as run {dup}", 409,
                                 ["Open that run, or reconcile again as a new run."])
        params = {"tolerance": f"{tol:.2f}", "books_source": books_source, "books_from": start.isoformat(),
                  "books_to": end.isoformat(), "client_gstin": two.client_gstin, "return_period": two.period}
        if dup:
            params["duplicate_of"] = dup
        run_id = self._create(company_id=company_id, client_label=label, kind="gst_2b",
                              period_label=two.period_label or f"{start:%m/%Y}", period_start=start.isoformat(),
                              period_end=end.isoformat(), params=params, sources=[], actor=actor)
        sources = self._save(run_id, items)
        if books_source == "tally":
            sources.append({"role": "books", "kind": "tally", "name": f"TallyPrime company '{company.tally_company}'"})
        self.repo.update_run(run_id, sources=sources)
        self._created(run_id, actor, label, "gst_2b", sources, params)
        return self.view(run_id)

    def start_vat(self, *, company_id: int | None, client_label: str | None, period_start: str, period_end: str,
                  boxes: str | None, boxes_file: tuple[str, bytes] | None, ledger_source: str,
                  gl_file: tuple[str, bytes] | None, tolerance, allow_duplicate: bool, actor: str) -> dict:
        try:
            tol = _tol(tolerance)
        except ValueError as e:
            raise self._werr(str(e)) from None
        try:
            start, end = date.fromisoformat(str(period_start)), date.fromisoformat(str(period_end))
        except ValueError:
            raise self._werr("period_start and period_end must be dates like 2026-03-31") from None
        if start > end:
            raise self._werr("the period starts after it ends")
        if (end - start).days + 1 > 400:
            raise self._werr("a VAT return covers at most about a year; choose a shorter period")
        if ledger_source not in ("quickbooks", "file"):
            raise self._werr("ledger_source must be quickbooks or file")
        company = self._company_arg(company_id)
        label = company.name if company else (client_label or "").strip()
        if not label:
            raise self._werr("name the client (or choose one)")
        items: list[tuple[str, str, bytes]] = []
        try:
            if boxes_file is not None:
                self._check_upload(boxes_file[0], boxes_file[1], "VAT boxes", BOX_EXTENSIONS)
                uk_vat.parse_boxes(boxes_file[1])
                items.append(("boxes", boxes_file[0], boxes_file[1]))
            elif boxes:
                ret = uk_vat.parse_boxes(boxes)
                items.append(("boxes", "boxes.json", json.dumps({f"box{n}": f"{v:.2f}" for n, v in ret.boxes.items()}).encode()))
            else:
                raise self._werr("give the nine VAT boxes (boxes) or upload them (boxes_file)")
        except uk_vat.VatError as e:
            raise self._werr(str(e)) from None
        if ledger_source == "quickbooks":
            if company is None or company.software != "quickbooks":
                raise self._werr("This client's books aren't in QuickBooks. Upload the general ledger instead.", 409)
            if not self._live_enabled("quickbooks"):
                raise self._werr("Reading QuickBooks directly isn't switched on. Upload the general ledger instead.", 409)
        else:
            if gl_file is None:
                raise self._werr("upload the general ledger (gl_file)")
            self._check_upload(gl_file[0], gl_file[1], "general ledger")
            try:
                ledger_file.refuse_wrong_file(gl_file[1], _safe_name(gl_file[0]), None)
            except (JournalFileError, TableError) as e:
                raise self._convert(e) from None
            items.append(("gl", gl_file[0], gl_file[1]))
        dup = None
        if ledger_source == "file":
            dup = self._duplicate(company_id, label, "uk_vat", [file_sha256(d) for _, _, d in items])
            if dup and not allow_duplicate:
                raise self._werr(f"These files were already reconciled as run {dup}", 409,
                                 ["Open that run, or reconcile again as a new run."])
        params = {"tolerance": f"{tol:.2f}", "ledger_source": ledger_source, "vat_accounts": None}
        if dup:
            params["duplicate_of"] = dup
        run_id = self._create(company_id=company_id, client_label=label, kind="uk_vat",
                              period_label=f"{start.isoformat()} to {end.isoformat()}", period_start=start.isoformat(),
                              period_end=end.isoformat(), params=params, sources=[], actor=actor)
        sources = self._save(run_id, items)
        if ledger_source == "quickbooks":
            sources.append({"role": "ledger", "kind": "quickbooks", "name": f"QuickBooks company {company.quickbooks_realm}"})
        self.repo.update_run(run_id, sources=sources)
        self._created(run_id, actor, label, "uk_vat", sources, params)
        return self.view(run_id)

    def start_sample(self, kind: str, actor: str) -> dict:
        if kind not in SAMPLE_FILES:
            raise self._werr("kind must be gst or vat")
        a, b = SAMPLE_FILES[kind]
        first, second = (SAMPLE_DIR / a).read_bytes(), (SAMPLE_DIR / b).read_bytes()
        if kind == "gst":
            two = gstr2b.read(first, a)
            params = {"tolerance": "1.00", "books_source": "file", "books_from": "2026-03-01", "books_to": "2026-03-31",
                      "client_gstin": two.client_gstin, "return_period": two.period}
            items = [("gstr2b", a, first), ("register", b, second)]
            run_id = self._create(company_id=None, client_label=SAMPLE_CLIENT[kind], kind="gst_2b", period_label=two.period_label,
                                  period_start="2026-03-01", period_end="2026-03-31", params=params, sources=[],
                                  is_sample=1, actor=actor)
            kind_name = "gst_2b"
        else:
            params = {"tolerance": "1.00", "ledger_source": "file", "vat_accounts": None}
            items = [("gl", a, first), ("boxes", b, second)]
            run_id = self._create(company_id=None, client_label=SAMPLE_CLIENT[kind], kind="uk_vat",
                                  period_label="2026-01-01 to 2026-03-31", period_start="2026-01-01", period_end="2026-03-31",
                                  params=params, sources=[], is_sample=1, actor=actor)
            kind_name = "uk_vat"
        sources = self._save(run_id, items)
        self.repo.update_run(run_id, sources=sources)
        self._created(run_id, actor, SAMPLE_CLIENT[kind], kind_name, sources, params)
        self.process(run_id)
        return self.view(run_id)

    # ---- the background job
    def mark_stale(self) -> None:
        for run_id in self.repo.stale_loading():
            self.repo.update_run(run_id, status="failed", error="Entryloc was closed while matching; start the run again")
            self.svc.audit.append("system", "recon_load_failed", {"run_id": run_id, "error": "Entryloc was closed while matching"})
        for run_id in self.repo.stale_explaining():
            self.repo.update_run(run_id, explain_status="idle")

    def _blob(self, run: dict, role: str):
        s = next((x for x in run["sources"] if x["role"] == role and x.get("stored")), None)
        return None if s is None else (s["name"], (self._dir(run["id"]) / s["stored"]).read_bytes())

    def _progress(self, run_id: int):
        def cb(done: int, total: int, label: str) -> None:
            self.repo.update_run(run_id, progress={"done": done, "total": total, "label": label})
        return cb

    def process(self, run_id: int) -> None:
        run = self._run(run_id)
        try:
            if run["kind"] == "gst_2b":
                self._process_gst(run)
            else:
                self._process_vat(run)
        except Exception as e:  # recorded on the run and in the activity log
            conv = self._convert(e)
            text = getattr(conv, "message", None) or str(conv) or type(e).__name__
            self.repo.update_run(run_id, status="failed", error=text[:1000])
            self._audit("system", "recon_load_failed", run_id, {"error": text[:1000]})

    @staticmethod
    def _in_range(d: GstDoc, start: date, end: date) -> bool:
        when = d.voucher_date or d.date
        return when is None or start <= when <= end

    def _process_gst(self, run: dict) -> None:
        run_id, p = run["id"], run["params"]
        start, end = date.fromisoformat(run["period_start"]), date.fromisoformat(run["period_end"])
        name, data = self._blob(run, "gstr2b")
        two = gstr2b.read(data, name)
        problems = list(two.problems)
        reg = self._blob(run, "register")
        if reg is not None:
            read = purchase_register.read_register(reg[1], reg[0])
        else:
            from .tally_purchases import read_purchases
            company = self.svc._company(run["company_id"])
            read = read_purchases(ReadOnlyTally(self.svc.tally), company.tally_company, start, end)
        problems += read.problems
        if read.rejected_total:
            problems.append(f"{read.rejected_total} register row(s) could not be read and were left out: " + "; ".join(read.rejected[:5]))
        books = [d for d in read.docs if self._in_range(d, start, end)]
        if len(books) != len(read.docs):
            problems.append(f"{len(read.docs) - len(books)} register row(s) fall outside {start} to {end} and were left out.")
        if two.client_gstin:
            problems.append(f"GSTR-2B is for GSTIN {two.client_gstin}. Entryloc doesn't hold the client's GSTIN, so check "
                            "that this is the right client.")
        for label, n in two.not_reconciled.items():
            problems.append(f"{label}: {n} entries in GSTR-2B are not reconciled in this version.")
        self._progress(run_id)(0, 1, "Matching")
        matched = gst_match.match(books, two.docs, Decimal(p["tolerance"]), two.client_gstin, two.period_end)
        rows = [m.to_json() for m in matched]
        summary = {**gst_match.summarise_rows(rows), "books_docs": len(books), "gstr2b_docs": len(two.docs),
                   "not_reconciled": two.not_reconciled, "client_gstin": two.client_gstin, "return_period": two.period}
        fp = _sha({"books": [d.to_json() for d in sorted(books, key=gst_match._key)],
                   "2b": [d.to_json() for d in sorted(two.docs, key=gst_match._key)],
                   "period": [run["period_start"], run["period_end"]]})
        rfp = self._results_fp(run, rows)
        self.repo.replace_items(run_id, rows)
        self.repo.update_run(run_id, status="done", summary=summary, problems=problems, input_fingerprint=fp,
                             results_fingerprint=rfp, progress={"done": 1, "total": 1, "label": "Done"}, error=None)
        self._audit("system", "recon_loaded", run_id, {"counts": {"books": len(books), "gstr2b": len(two.docs)},
                                                      "input_fingerprint": fp, "problems": len(problems)})
        self._audit("system", "recon_matched", run_id, {"summary": {k: v["count"] for k, v in summary["buckets"].items()},
                                                       "itc_at_risk": summary["itc_at_risk"], "results_fingerprint": rfp})

    @staticmethod
    def _results_fp(run: dict, rows: list[dict]) -> str:
        def ref(d):
            return None if not d else [d.get("ref"), d.get("number"), d.get("supplier_gstin")]
        body = [[r["bucket"], ref(r.get("books")) if "supplier_gstin" in (r.get("books") or {}) else (r.get("books") or {}).get("box"),
                 ref(r.get("other")), sorted(set(r["flags"])), r["itc_at_risk"], (r.get("books") or {}).get("difference")]
                for r in rows]
        return _sha({"recon_version": RECON_VERSION, "kind": run["kind"], "tolerance": run["params"].get("tolerance"),
                     "vat_accounts": run["params"].get("vat_accounts"), "items": body})

    def _ledger(self, run: dict):
        cache = self._dir(run["id"]) / "ledger.json"
        if cache.exists():
            return uk_vat.load_ledger(json.loads(cache.read_text(encoding="utf-8")))
        start, end = date.fromisoformat(run["period_start"]), date.fromisoformat(run["period_end"])
        pre = preset("uk", start, end)
        gl = self._blob(run, "gl")
        if gl is not None:
            ds = ledger_file.load_dataset_from_files(gl[1], gl[0], None, None, period_start=start, period_end=end,
                                                     jurisdiction="uk", tz=pre["timezone"], currency=pre["currency"])
        else:
            company = self.svc._company(run["company_id"])
            ds = QboJournalReader(ReadOnlyQuickBooks(self.svc._qb(company)), start, end, pre["timezone"], pre["currency"],
                                  self._progress(run["id"])).read()
        cache.parent.mkdir(parents=True, exist_ok=True)
        cache.write_text(json.dumps(uk_vat.dump_ledger(ds), ensure_ascii=False), encoding="utf-8")
        return ds

    def _vat_items(self, run: dict, ds, accounts: list[str] | None):
        ret = uk_vat.parse_boxes(self._blob(run, "boxes")[1])
        analysis = uk_vat.analyse(ds, accounts)
        rows = uk_vat.compare(ret, analysis, Decimal(run["params"]["tolerance"]))
        arith = uk_vat.arithmetic_checks(ret)
        items = [{"bucket": "BOX", "books": r, "itc_at_risk": "0.00",
                  "flags": [] if r["status"] in ("ties", "not_compared") else [r["status"]]} for r in rows]
        for key, bucket in (("settlements", "SETTLEMENT"), ("unclassified", "UNCLASSIFIED"), ("no_vat", "NO_VAT")):
            items += [{"bucket": bucket, "books": j, "itc_at_risk": "0.00", "flags": []} for j in analysis[key]]
        return ret, analysis, arith, items

    def _process_vat(self, run: dict) -> None:
        ds = self._ledger(run)
        problems = list(ds.load_problems)
        if ds.rejected_total:
            problems.append(f"{ds.rejected_total} ledger row(s) could not be read and were left out.")
        ret, analysis, arith, items = self._vat_items(run, ds, run["params"].get("vat_accounts"))
        problems += ret.problems
        problems.append(uk_vat.SCHEME_NOTE)
        if not analysis["vat_accounts"]:
            problems.append("No VAT account was found in the ledger: choose the VAT control account(s) under VAT accounts.")
        self._finish_vat(run, ds, ret, analysis, arith, items, problems, first=True)

    def _finish_vat(self, run, ds, ret, analysis, arith, items, problems, first: bool) -> None:
        run_id = run["id"]
        boxes = [i["books"] for i in items if i["bucket"] == "BOX"]
        summary = {"arithmetic": arith, "arithmetic_ok": all(c["ok"] for c in arith), "vat_accounts": analysis["vat_accounts"],
                   "vat_account_names": [ds.accounts[a].name if a in ds.accounts else a for a in analysis["vat_accounts"]],
                   "scheme_note": uk_vat.SCHEME_NOTE, "differing_boxes": [b["box"] for b in boxes if b["status"] == "differs"],
                   "informational_boxes": [b["box"] for b in boxes if b["status"] == "informational"],
                   "counts": {"settlements": len(analysis["settlements"]), "unclassified": len(analysis["unclassified"]),
                              "no_vat": len(analysis["no_vat"]), "vat_lines": len(analysis["vat_lines"])},
                   "vat_lines": analysis["vat_lines"][:2000], "journals": len(ds.journals), "currency": ds.currency}
        fp = _sha({"ledger": uk_vat.dump_ledger(ds), "boxes": {n: f"{v:.2f}" for n, v in ret.boxes.items()}})
        rfp = self._results_fp(run, items)
        self.repo.replace_items(run_id, items)
        self.repo.update_run(run_id, status="done", summary=summary, problems=problems, input_fingerprint=fp,
                             results_fingerprint=rfp, progress={"done": 1, "total": 1, "label": "Done"}, error=None)
        if first:
            self._audit("system", "recon_loaded", run_id, {"counts": {"journals": len(ds.journals)}, "input_fingerprint": fp,
                                                          "problems": len(problems)})
        self._audit("system", "recon_matched", run_id, {
            "summary": {"differing_boxes": summary["differing_boxes"], "arithmetic_ok": summary["arithmetic_ok"],
                        "vat_accounts": summary["vat_accounts"]}, "results_fingerprint": rfp})

    def vat_accounts(self, run_id: int) -> dict:
        run = self._run(run_id)
        if run["kind"] != "uk_vat":
            raise self._werr("Only a UK VAT reconciliation has VAT accounts.", 404)
        ds = self._ledger(run)
        return {"selected": run["summary"].get("vat_accounts", []),
                "accounts": [{"key": k, "name": a.name, "code": a.code, "cls": a.cls} for k, a in sorted(ds.accounts.items())]}

    def set_vat_accounts(self, run_id: int, accounts: list, actor: str) -> dict:
        run = self._run(run_id)
        if run["kind"] != "uk_vat":
            raise self._werr("Only a UK VAT reconciliation has VAT accounts.", 404)
        if run["status"] != "done":
            raise self._werr("The run isn't finished.", 409)
        if run_id in self._explaining or run["explain_status"] == "running":
            raise self._werr("The AI is explaining this run; wait for it to finish.", 409)
        if not isinstance(accounts, list) or not all(isinstance(a, str) for a in accounts):
            raise self._werr("accounts must be a list of account keys")
        ds = self._ledger(run)
        unknown = [a for a in accounts if a not in ds.accounts]
        if unknown:
            raise self._werr(f"account {unknown[0]!r} isn't in this ledger")
        before = run["summary"].get("vat_accounts", [])
        params = {**run["params"], "vat_accounts": sorted(set(accounts))}
        self.repo.update_run(run_id, params=params)
        run = self._run(run_id)
        ret, analysis, arith, items = self._vat_items(run, ds, params["vat_accounts"])
        problems = [p for p in run["problems"] if not p.startswith("No VAT account")]
        if not analysis["vat_accounts"]:
            problems.append("No VAT account was found in the ledger: choose the VAT control account(s) under VAT accounts.")
        self._audit(actor, "recon_vat_accounts_changed", run_id, {"from": before, "to": params["vat_accounts"]})
        self._finish_vat(run, ds, ret, analysis, arith, items, problems, first=False)
        return self.view(run_id)

    # ---- reading
    def list_runs(self, company_id: int | None = None, kind: str | None = None) -> list[dict]:
        out = []
        for r in self.repo.list_runs(company_id, kind):
            s = r["summary"]
            out.append({**{k: r[k] for k in ("id", "kind", "client_label", "period_label", "status", "is_sample", "created_at",
                                             "created_by")},
                        "summary": {k: s[k] for k in ("itc_at_risk", "differing_boxes", "arithmetic_ok") if k in s}})
        return out

    def view(self, run_id: int) -> dict:
        r = self._run(run_id)
        probable_open = 0
        if r["kind"] == "gst_2b":
            _, probable = self.repo.items(run_id, "PROBABLE_MATCH")
            probable_open = len(probable)
        summary = {k: v for k, v in r["summary"].items() if k != "vat_lines"}
        return {"id": r["id"], "kind": r["kind"], "client_label": r["client_label"], "company_id": r["company_id"],
                "period_label": r["period_label"], "period_start": r["period_start"], "period_end": r["period_end"],
                "status": r["status"], "progress": r["progress"], "summary": summary, "problems": r["problems"],
                "error": r["error"], "params": r["params"], "bucket_counts": self.repo.bucket_counts(run_id),
                "sources": [{k: s.get(k) for k in ("role", "kind", "name", "sha256", "bytes")} for s in r["sources"]],
                "explain": {"status": r["explain_status"], "progress": r["explain_progress"],
                            "model_configured": self.svc.llm is not None},
                "probable_open": probable_open,
                "input_fingerprint": r["input_fingerprint"], "results_fingerprint": r["results_fingerprint"],
                "is_sample": r["is_sample"], "recon_version": r["recon_version"], "engine_version": r["engine_version"],
                "created_by": r["created_by"], "created_at": r["created_at"]}

    def items(self, run_id: int, bucket: str | None = None, offset: int = 0, limit: int = 200) -> dict:
        run = self._run(run_id)
        valid = gst_match.BUCKETS if run["kind"] == "gst_2b" else VAT_BUCKETS
        if bucket and bucket not in valid:
            raise self._werr(f"unknown bucket {bucket!r}", 404)
        offset, limit = min(max(0, int(offset)), 2 ** 62), min(max(1, int(limit)), 1000)
        total, rows = self.repo.items(run_id, bucket, offset, limit)
        out = []
        for r in rows:
            row = {k: r[k] for k in ("item_no", "bucket", "books", "other", "diffs", "itc_at_risk", "reason", "decision",
                                    "decided_by", "decided_at", "decision_note", "explanation", "ai_status", "ai_problem")}
            row["flags"] = sorted(set(r["flags"]))
            row["meaning"] = BUCKET_MEANING.get(r["bucket"], "")
            row["supplier_note"] = supplier_note(run, r)
            out.append(row)
        return {"total": total, "rows": out}

    def item(self, run_id: int, n: int) -> dict:
        self._run(run_id)
        total, rows = self.repo.items(run_id, None, 0, None)
        if not any(r["item_no"] == n for r in rows):
            raise self._werr("item not found in this run", 404)
        return next(r for r in self.items(run_id, None, n - 1, 1)["rows"] if r["item_no"] == n)

    def decide(self, run_id: int, n: int, decision: str, note: str, actor: str) -> dict:
        run = self._run(run_id)
        if run["kind"] != "gst_2b":
            raise self._werr("Only a GST reconciliation has probable matches.", 404)
        if decision not in DECISIONS:
            raise self._werr("decision must be confirm or reject")
        if run["explain_status"] == "running" or run_id in self._explaining:
            raise self._werr("The AI is explaining this run; wait for it to finish.", 409)
        with self._lock:
            item = self.repo.item(run_id, n)
            if item is None:
                raise self._werr("item not found in this run", 404)
            if item["decision"]:
                raise self._werr(f"This probable match was already {item['decision']}.", 409)
            if item["bucket"] != "PROBABLE_MATCH":
                raise self._werr("Only a probable match can be confirmed or rejected.", 409)
            note = (note or "").strip()[:500]
            if decision == "confirm":
                self._update_bucket(run_id, n, "MATCHED", [*item["flags"], "confirmed_by_user"], "0.00", keep_other=True)
            else:
                b = item["books"]
                at_risk = "0.00" if b["doc_type"] == "CRN" else f"{sum((Decimal(b[h]) for h in gst_match.TAX_HEADS), Decimal('0')):.2f}"
                self._update_bucket(run_id, n, "IN_BOOKS_NOT_IN_2B", [f for f in item["flags"] if f != "rounding"], at_risk,
                                    keep_other=False)
                self._append_item(run_id, item["other"], [f for f in item["flags"] if f in ("itc_not_available_in_2b", "reverse_charge")])
            self.repo.update_item(run_id, n, decision=decision + "ed" if decision == "reject" else "confirmed",
                                  decided_by=_who(actor), decided_at=now_utc(), decision_note=note)
            _, rows = self.repo.items(run_id)
            run = self._run(run_id)
            summary = {**run["summary"], **gst_match.summarise_rows(rows)}
            fp = self._results_fp(run, rows)
            self.repo.update_run(run_id, summary=summary, results_fingerprint=fp)
        self._audit(actor, "recon_item_decided", run_id, {"item_no": n, "decision": decision, "note": note,
                                                        "results_fingerprint": fp, "itc_at_risk": summary["itc_at_risk"]})
        return self.item(run_id, n)

    def _update_bucket(self, run_id: int, n: int, bucket: str, flags: list, at_risk: str, keep_other: bool) -> None:
        with self.svc.store.connect() as conn:
            conn.execute("UPDATE recon_items SET bucket = ?, flags = ?, itc_at_risk = ?, reason = ''"
                         + ("" if keep_other else ", other = NULL, diffs = '{}'") + " WHERE run_id = ? AND item_no = ?",
                         (bucket, json.dumps(sorted(set(flags))), at_risk, run_id, n))

    def _append_item(self, run_id: int, other: dict, flags: list) -> None:
        with self.svc.store.connect() as conn:
            n = conn.execute("SELECT COALESCE(MAX(item_no), 0) + 1 FROM recon_items WHERE run_id = ?", (run_id,)).fetchone()[0]
            conn.execute("INSERT INTO recon_items (run_id, item_no, bucket, books, other, diffs, flags, itc_at_risk, reason) "
                         "VALUES (?,?,?,?,?,?,?,?,?)",
                         (run_id, n, "IN_2B_NOT_IN_BOOKS", None, json.dumps(other), "{}", json.dumps(sorted(set(flags))),
                          "0.00", "pairing rejected by a person"))

    # ---- explanations, report, validation
    def start_explain(self, run_id: int, actor: str, limit: int = 300) -> dict:
        run = self._run(run_id)
        if not isinstance(limit, int) or isinstance(limit, bool) or not 1 <= limit <= EXPLAIN_MAX:
            raise self._werr(f"limit must be a whole number from 1 to {EXPLAIN_MAX}")
        if run["status"] != "done":
            raise self._werr("The reconciliation isn't finished; there is nothing to explain yet.", 409)
        if self.svc.llm is None:
            raise self._werr("No AI model is configured. The results and the report are complete without explanations.", 503)
        with self._lock:
            if run_id in self._explaining or run["explain_status"] == "running":
                raise self._werr("The AI is already explaining this run.", 409)
            self._explaining.add(run_id)
        self.repo.update_run(run_id, explain_status="running", explain_progress={"limit": limit, "attempted": 0})
        return {"started": True, "limit": limit}

    def explain(self, run_id: int, limit: int, actor: str) -> None:
        from .explain import run_explain_job
        try:
            run_explain_job(self, run_id, limit, actor)
        except Exception as e:  # never leave the run stuck on 'running'
            self.repo.update_run(run_id, explain_status="failed", explain_progress={"message": str(e)[:300]})
            self.svc.audit.append("system", "recon_explain_failed", {"run_id": run_id, "error": str(e)[:300]})
        finally:
            with self._lock:
                self._explaining.discard(run_id)

    def report(self, run_id: int, actor: str) -> bytes:
        from .report import build_report
        run = self._run(run_id)
        if run["status"] != "done":
            raise self._werr("The reconciliation isn't finished.", 409)
        data = build_report(self, run_id)
        self._audit(actor, "recon_report_exported", run_id, {"sha256": file_sha256(data),
                                                           "results_fingerprint": run["results_fingerprint"]})
        return data

    def report_names(self, run_id: int) -> tuple[str, str]:
        run = self._run(run_id)
        kind = "gst" if run["kind"] == "gst_2b" else "vat"
        period = run["period_end"] or "period"
        plain = "".join(ch if (ch.isascii() and ch.isalnum()) else "-" for ch in run["client_label"]).strip("-")[:40] or "client"
        shown = "".join(ch for ch in run["client_label"] if ch.isprintable() and ch not in '\\/:*?"<>|;,\'').strip(" .-")[:40]
        return (f"entryloc-{kind}-reconciliation-{plain}-{period}-run{run_id}.xlsx",
                f"entryloc-{kind}-reconciliation-{shown or 'client'}-{period}-run{run_id}.xlsx")

    def validation(self, run_id: int) -> dict:
        from .validation import check_run
        run = self._run(run_id)
        if not run["is_sample"]:
            raise self._werr("Only sample runs can be checked against expected results.", 404)
        _, rows = self.repo.items(run_id)
        return {**check_run(run, rows), "results_stale": False}
