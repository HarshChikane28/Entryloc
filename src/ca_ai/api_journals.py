"""Audit mode (journal testing) routes. Contract: docs/API.md."""
from __future__ import annotations

import urllib.parse

import json

from fastapi import APIRouter, BackgroundTasks, File, Form, Query, UploadFile
from fastapi.responses import Response
from pydantic import BaseModel, Field

from .api_common import Signed
from .auth import CURRENT_USER
from .journals.model import MAX_FILE_BYTES
from .service import Service, WorkflowError

XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


class RunIn(BaseModel):
    company_id: int
    source: str = Field(description="tally or quickbooks")
    period_start: str
    period_end: str
    jurisdiction: str = "uk"


class SampleIn(BaseModel):
    variant: str = "main"


class ClassesIn(Signed):
    classes: dict[str, str]
    reviewer: str = ""


class ParamsIn(Signed):
    params: dict
    reviewer: str = ""


class TestIn(Signed):
    override_reason: str | None = None
    reviewer: str = ""


class ExplainIn(Signed):
    limit: int = 300
    reviewer: str = ""


def _actor() -> str:
    return f"ca:{CURRENT_USER.get().display_name}"


def _read_upload(file: UploadFile | None, what: str) -> tuple[str, bytes] | None:
    if file is None:
        return None
    data = file.file.read(MAX_FILE_BYTES + 1)
    if len(data) > MAX_FILE_BYTES:
        raise WorkflowError(f"the {what} file is larger than 100 MB; split it by period", 413)
    return file.filename or what, data


def create_router(svc: Service) -> APIRouter:
    jt = svc.journal_testing
    router = APIRouter(prefix="/journal-testing", tags=["audit mode"])

    @router.get("/tests")
    def tests():
        return jt.catalogue()

    @router.get("/presets")
    def presets():
        return jt.presets()

    @router.get("/sources")
    def sources():
        return jt.sources()

    @router.post("/preview")
    def preview(gl_file: UploadFile = File(...), date_order: str | None = Form(None), jurisdiction: str = Form("uk"),
                column_map: str | None = Form(None)):
        name, data = _read_upload(gl_file, "general ledger")
        return jt.preview_file(data, name, date_order, jurisdiction, _json_map(column_map))

    @router.get("/runs")
    def runs(company_id: int | None = Query(None)):
        return jt.list_runs(company_id)

    @router.post("/runs", status_code=202)
    def start_run(body: RunIn, background: BackgroundTasks):
        view = jt.start_from_books(body.company_id, body.source, body.period_start, body.period_end, body.jurisdiction,
                                   _actor())
        background.add_task(jt.load, view["id"])
        return view

    @router.post("/runs/upload", status_code=202)
    def start_upload(background: BackgroundTasks, period_start: str = Form(...), period_end: str = Form(...),
                     jurisdiction: str = Form("uk"), gl_file: UploadFile = File(...), tb_file: UploadFile | None = File(None),
                     company_id: int | None = Form(None), client_label: str | None = Form(None),
                     date_order: str | None = Form(None), column_map: str | None = Form(None),
                     allow_duplicate: bool = Form(False)):
        gl = _read_upload(gl_file, "general ledger")
        tb = _read_upload(tb_file, "trial balance") if tb_file is not None and tb_file.filename else None
        view = jt.start_from_files(company_id, client_label, period_start, period_end, jurisdiction, gl, tb,
                                   _json_map(column_map), date_order or None, allow_duplicate, _actor())
        background.add_task(jt.load, view["id"])
        return view

    @router.post("/sample", status_code=201)
    def sample(body: SampleIn):
        return jt.start_sample(body.variant, _actor())

    @router.get("/runs/{run_id}")
    def run(run_id: int):
        return jt.view(run_id)

    @router.get("/runs/{run_id}/completeness")
    def completeness(run_id: int):
        return jt.completeness(run_id)

    @router.get("/runs/{run_id}/accounts")
    def accounts(run_id: int):
        return jt.accounts(run_id)

    @router.put("/runs/{run_id}/accounts")
    def put_accounts(run_id: int, body: ClassesIn):
        return jt.set_classes(run_id, body.classes, _actor())

    @router.put("/runs/{run_id}/parameters")
    def put_parameters(run_id: int, body: ParamsIn):
        return jt.set_params(run_id, body.params, _actor())

    @router.post("/runs/{run_id}/test")
    def test(run_id: int, body: TestIn):
        return jt.run_tests(run_id, _actor(), body.override_reason)

    @router.get("/runs/{run_id}/exceptions")
    def exceptions(run_id: int, test_id: str | None = Query(None), offset: int = Query(0, ge=0, le=2 ** 62),
                   limit: int = Query(200, ge=1, le=1000)):
        return jt.exceptions(run_id, test_id, offset, limit)

    @router.get("/runs/{run_id}/journals/{jkey:path}")
    def journal(run_id: int, jkey: str):
        return jt.journal(run_id, jkey)

    @router.post("/runs/{run_id}/explain", status_code=202)
    def explain(run_id: int, body: ExplainIn, background: BackgroundTasks):
        started = jt.start_explain(run_id, _actor(), body.limit)
        background.add_task(jt.explain, run_id, body.limit, _actor())
        return started

    @router.get("/runs/{run_id}/workpaper.xlsx")
    def workpaper(run_id: int):
        data = jt.workpaper(run_id, _actor())
        name = jt.workpaper_filename(run_id)  # ASCII, for old clients
        full = jt.workpaper_download_name(run_id)  # the client's own name, in any script (RFC 5987)
        header = f'attachment; filename="{name}"'
        if not full.isascii():
            header += f"; filename*=UTF-8''{urllib.parse.quote(full, safe='')}"
        return Response(data, media_type=XLSX, headers={"Content-Disposition": header})

    @router.get("/runs/{run_id}/validation")
    def validation(run_id: int):
        return jt.validation(run_id)

    return router


def _json_map(text: str | None) -> dict | None:
    if not text or not text.strip():
        return None
    try:
        value = json.loads(text)
    except ValueError:
        raise WorkflowError("the column map isn't valid JSON") from None
    if not isinstance(value, dict):
        raise WorkflowError("the column map must be an object of role: column heading")
    return value
