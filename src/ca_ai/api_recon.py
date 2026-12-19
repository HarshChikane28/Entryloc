"""GST/VAT reconciliation routes. Contract: docs/API.md."""
from __future__ import annotations

import urllib.parse

from fastapi import APIRouter, BackgroundTasks, File, Form, Query, UploadFile
from fastapi.responses import Response
from pydantic import BaseModel

from .api_common import Signed
from .api_journals import XLSX, _actor, _read_upload
from .service import Service


class SampleIn(BaseModel):
    kind: str = "gst"


class DecisionIn(Signed):
    decision: str
    note: str = ""
    reviewer: str = ""


class AccountsIn(Signed):
    accounts: list[str]
    reviewer: str = ""


class ExplainIn(Signed):
    limit: int = 300
    reviewer: str = ""


def create_router(svc: Service) -> APIRouter:
    rec = svc.reconciliation
    router = APIRouter(prefix="/reconciliations", tags=["reconciliation"])

    @router.get("/sources")
    def sources():
        return rec.sources()

    @router.post("/gst", status_code=202)
    def start_gst(background: BackgroundTasks, gstr2b_file: UploadFile = File(...), books_source: str = Form("file"),
                  books_file: UploadFile | None = File(None), books_from: str | None = Form(None),
                  books_to: str | None = Form(None), company_id: int | None = Form(None),
                  client_label: str | None = Form(None), tolerance: str | None = Form(None),
                  allow_duplicate: bool = Form(False)):
        two = _read_upload(gstr2b_file, "GSTR-2B")
        books = _read_upload(books_file, "purchase register") if books_file is not None and books_file.filename else None
        view = rec.start_gst(company_id=company_id, client_label=client_label, gstr2b_file=two, books_source=books_source,
                             books_file=books, books_from=books_from or None, books_to=books_to or None, tolerance=tolerance,
                             allow_duplicate=allow_duplicate, actor=_actor())
        background.add_task(rec.process, view["id"])
        return view

    @router.post("/vat", status_code=202)
    def start_vat(background: BackgroundTasks, period_start: str = Form(...), period_end: str = Form(...),
                  boxes: str | None = Form(None), boxes_file: UploadFile | None = File(None),
                  ledger_source: str = Form("file"), gl_file: UploadFile | None = File(None),
                  company_id: int | None = Form(None), client_label: str | None = Form(None),
                  tolerance: str | None = Form(None), allow_duplicate: bool = Form(False)):
        bx = _read_upload(boxes_file, "VAT boxes") if boxes_file is not None and boxes_file.filename else None
        gl = _read_upload(gl_file, "general ledger") if gl_file is not None and gl_file.filename else None
        view = rec.start_vat(company_id=company_id, client_label=client_label, period_start=period_start,
                             period_end=period_end, boxes=boxes, boxes_file=bx, ledger_source=ledger_source, gl_file=gl,
                             tolerance=tolerance, allow_duplicate=allow_duplicate, actor=_actor())
        background.add_task(rec.process, view["id"])
        return view

    @router.post("/sample", status_code=201)
    def sample(body: SampleIn):
        return rec.start_sample(body.kind, _actor())

    @router.get("")
    def runs(company_id: int | None = Query(None), kind: str | None = Query(None)):
        return rec.list_runs(company_id, kind)

    @router.get("/{run_id}")
    def run(run_id: int):
        return rec.view(run_id)

    @router.get("/{run_id}/items")
    def items(run_id: int, bucket: str | None = Query(None), offset: int = Query(0, ge=0, le=2 ** 62), limit: int = Query(200, ge=1, le=1000)):
        return rec.items(run_id, bucket, offset, limit)

    @router.post("/{run_id}/items/{n}/decision")
    def decision(run_id: int, n: int, body: DecisionIn):
        return rec.decide(run_id, n, body.decision, body.note, _actor())

    @router.get("/{run_id}/vat-accounts")
    def get_vat_accounts(run_id: int):
        return rec.vat_accounts(run_id)

    @router.put("/{run_id}/vat-accounts")
    def put_vat_accounts(run_id: int, body: AccountsIn):
        return rec.set_vat_accounts(run_id, body.accounts, _actor())

    @router.post("/{run_id}/explain", status_code=202)
    def explain(run_id: int, body: ExplainIn, background: BackgroundTasks):
        started = rec.start_explain(run_id, _actor(), body.limit)
        background.add_task(rec.explain, run_id, body.limit, _actor())
        return started

    @router.get("/{run_id}/report.xlsx")
    def report(run_id: int):
        data = rec.report(run_id, _actor())
        plain, full = rec.report_names(run_id)
        header = f'attachment; filename="{plain}"'
        if not full.isascii():
            header += f"; filename*=UTF-8''{urllib.parse.quote(full, safe='')}"
        return Response(data, media_type=XLSX, headers={"Content-Disposition": header})

    @router.get("/{run_id}/validation")
    def validation(run_id: int):
        return rec.validation(run_id)

    return router
