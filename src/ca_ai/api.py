"""Local HTTP API for the frontend. Run it with `python -m ca_ai serve`: it listens on 127.0.0.1 only.

Interactive docs: http://127.0.0.1:8765/docs · contract: docs/API.md
"""
from __future__ import annotations

from pathlib import Path

from fastapi import BackgroundTasks, FastAPI, File, Form, Query, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, Field

from . import __version__
from .config import Settings
from .ledgers import Ledger, read_ledgers
from .service import Service, WorkflowError
from .tables import TableError

# The frontend runs on this PC too: a Tauri window or a local dev server.
LOCAL_ORIGINS = r"^(https?://(localhost|127\.0\.0\.1)(:\d+)?|tauri://localhost|https?://tauri\.localhost)$"


class CompanyIn(BaseModel):
    name: str
    tally_company: str | None = Field(None, description="Company name in Tally (default: same as name)")
    shadow_company: str | None = Field(None, description="Shadow copy in Tally (default: '<tally_company> (Shadow)')")


class NumberingIn(BaseModel):
    voucher_numbering: str = Field(..., description="next_free or batch_pattern (both built)")
    reviewer: str


class LedgerIn(BaseModel):
    name: str
    group: str = ""


class LedgersIn(BaseModel):
    ledgers: list[LedgerIn]


class ReviewIn(BaseModel):
    ledger: str
    reviewer: str
    note: str = ""


class ApproveIn(BaseModel):
    reviewer: str


class PostLiveIn(BaseModel):
    reviewer: str
    confirm: bool = False


class ForgetRuleIn(BaseModel):
    key: str
    drcr: str
    reviewer: str


class NewLedgerIn(BaseModel):
    name: str
    group: str = Field(..., description="One of Tally's groups, e.g. Sundry Creditors")
    details: dict = Field(default_factory=dict, description="Optional: gstin, gst_registration_type, pan, address "
                          "(list of lines), state, country, pincode, bank_holder, bank_account, bank_ifsc, bank_name, bank_branch")
    proposed_by: str
    reason: str = ""


class LineNewLedgerIn(BaseModel):
    name: str
    group: str
    details: dict = Field(default_factory=dict)
    reviewer: str
    note: str = ""


class ApproveNewLedgerIn(BaseModel):
    reviewer: str
    name: str | None = Field(None, description="Correct the proposed name")
    group: str | None = Field(None, description="Correct the proposed group")
    details: dict | None = Field(None, description="Replace the proposed details")


class RejectNewLedgerIn(BaseModel):
    reviewer: str
    reason: str = ""


class ModelIn(BaseModel):
    provider: str = Field(description="ollama, or openai for any OpenAI-style server on this PC")
    url: str | None = Field(None, description="The server's address on this PC (default: the provider's usual one)")
    model: str = Field(min_length=1, max_length=200)
    reviewer: str


class ModelCheckIn(BaseModel):
    provider: str | None = Field(None, description="Leave out to check the model in use now")
    url: str | None = None
    model: str | None = None


class ReviewerIn(BaseModel):
    reviewer: str


class ChatTurn(BaseModel):
    role: str
    content: str


class ChatIn(BaseModel):
    question: str = Field(min_length=1, max_length=2000)
    history: list[ChatTurn] = Field(default_factory=list, max_length=40)


class AskIn(BaseModel):
    question: str = Field(min_length=1, max_length=2000)


def create_app(service: Service | None = None, jobs=None) -> FastAPI:
    svc = service or Service.from_settings(Settings.from_env())
    from .jobs import Jobs

    job_runner = jobs or Jobs(svc)
    app = FastAPI(title="CA AI backend", version=__version__,
                  description="Local-only API: the model decides, code acts, the shadow company checks, the CA approves.")
    app.add_middleware(CORSMiddleware, allow_origin_regex=LOCAL_ORIGINS, allow_methods=["*"], allow_headers=["*"])

    @app.exception_handler(WorkflowError)
    def workflow_error(_request, exc: WorkflowError):
        return JSONResponse(status_code=exc.status, content={"detail": exc.message, "problems": exc.problems})

    @app.get("/health")
    def health():
        return svc.health()

    # ---- the AI model (bring your own model: Ollama or any OpenAI-style server on this PC)
    @app.get("/model")
    def get_model():
        return svc.model_info()

    @app.get("/model/server-models")
    def server_models(provider: str, url: str | None = None):
        return svc.server_models(provider, url)

    @app.post("/model/check")
    def check_model(body: ModelCheckIn | None = None):
        body = body or ModelCheckIn()
        if body.provider and not body.model:
            raise WorkflowError("name the model to check", 400)
        return svc.check_model(body.provider, body.url, body.model)

    @app.put("/model")
    def set_model(body: ModelIn):
        return svc.set_model(body.provider, body.url, body.model, body.reviewer)

    @app.post("/model/reset")
    def reset_model(body: ReviewerIn):
        return svc.reset_model(body.reviewer)

    # ---- companies and ledgers
    @app.get("/companies")
    def list_companies():
        return svc.companies()

    @app.post("/companies", status_code=201)
    def create_company(body: CompanyIn):
        return svc.create_company(body.name, body.tally_company, body.shadow_company)

    @app.get("/companies/{company_id}")
    def get_company(company_id: int):
        return svc.company(company_id)

    @app.put("/companies/{company_id}/voucher-numbering")
    def set_voucher_numbering(company_id: int, body: NumberingIn):
        return svc.set_voucher_numbering(company_id, body.voucher_numbering, body.reviewer)

    @app.get("/voucher-numbering")
    def numbering_choices():
        from .numbering import BUILT, CHOICES
        return [{"choice": k, "label": v, "available": k in BUILT} for k, v in CHOICES.items()]

    @app.get("/companies/{company_id}/ledgers")
    def get_ledgers(company_id: int):
        return svc.ledgers(company_id)

    @app.put("/companies/{company_id}/ledgers")
    def put_ledgers(company_id: int, body: LedgersIn):
        return svc.set_ledgers(company_id, [Ledger(x.name, x.group) for x in body.ledgers], source="API")

    @app.post("/companies/{company_id}/ledgers/upload")
    def upload_ledgers(company_id: int, file: UploadFile = File(...)):
        try:
            ledgers = read_ledgers(file.file.read(), file.filename or "ledgers.csv")
        except TableError as e:
            raise WorkflowError(str(e)) from None
        return svc.set_ledgers(company_id, ledgers, source=f"file {file.filename}")

    @app.post("/companies/{company_id}/ledgers/sync")
    def sync_ledgers(company_id: int):
        return svc.sync_ledgers_from_tally(company_id)

    # ---- statement batches
    @app.get("/companies/{company_id}/batches")
    def list_batches(company_id: int):
        return svc.batches(company_id)

    @app.post("/companies/{company_id}/batches", status_code=201)
    def create_batch(company_id: int, background: BackgroundTasks, file: UploadFile = File(...),
                     bank_ledger: str = Form(...)):
        view = svc.create_batch(company_id, file.filename or "statement.csv", file.file.read(), bank_ledger)
        background.add_task(svc.map_batch, view["id"])  # the model can take minutes; poll GET /batches/{id}
        return view

    @app.get("/batches/{batch_id}")
    def get_batch(batch_id: int):
        return svc.batch_view(batch_id)

    @app.post("/batches/{batch_id}/map")
    def map_batch(batch_id: int, background: BackgroundTasks):
        background.add_task(svc.map_batch, batch_id)
        return {"batch_id": batch_id, "mapping": "started"}

    @app.patch("/batches/{batch_id}/lines/{line_no}")
    def review_line(batch_id: int, line_no: int, body: ReviewIn):
        return svc.review_line(batch_id, line_no, body.ledger, body.reviewer, body.note)

    @app.post("/batches/{batch_id}/lines/{line_no}/new-ledger", status_code=201)
    def line_new_ledger(batch_id: int, line_no: int, body: LineNewLedgerIn):
        return svc.line_new_ledger(batch_id, line_no, body.name, body.group, body.details, body.reviewer, body.note)

    # ---- jobs: the model works a Tally import sheet into the copy company; the CA approves; the same entries go live
    @app.post("/companies/{company_id}/jobs", status_code=201)
    def start_job(company_id: int, background: BackgroundTasks, file: UploadFile = File(...)):
        name = Path(file.filename or "sheet.xlsx").name
        uploads = svc.settings.data_dir / "uploads"
        uploads.mkdir(parents=True, exist_ok=True)
        job_id = job_runner.start(company_id, uploads / name)
        saved = uploads / f"job{job_id}-{name}"
        saved.write_bytes(file.file.read())
        background.add_task(_run_job, job_id, saved)  # the model takes minutes; poll GET /jobs/{id}
        return job_runner.view(job_id)

    def _run_job(job_id, saved):
        try:
            job_runner.run(job_id, saved)
        except Exception:  # recorded on the job (status failed) and in the audit log
            pass

    @app.get("/companies/{company_id}/jobs")
    def list_jobs(company_id: int):
        return job_runner.list(company_id)

    @app.get("/jobs/{job_id}")
    def get_job(job_id: int):
        return job_runner.view(job_id)

    @app.post("/jobs/{job_id}/approve")
    def approve_job(job_id: int, body: ApproveIn):
        return job_runner.approve(job_id, body.reviewer)

    @app.post("/jobs/{job_id}/post-live")
    def post_job_live(job_id: int, body: PostLiveIn):
        return job_runner.post_live(job_id, body.reviewer, body.confirm)

    # ---- new ledgers: proposed → approved → created in Tally when the batch is posted
    @app.get("/companies/{company_id}/new-ledgers")
    def list_new_ledgers(company_id: int, status: str | None = Query(None, pattern="^(proposed|approved|created|rejected)$")):
        return svc.new_ledgers(company_id, status)

    @app.post("/companies/{company_id}/new-ledgers", status_code=201)
    def propose_new_ledger(company_id: int, body: NewLedgerIn):
        return svc.propose_new_ledger(company_id, body.name, body.group, body.details, body.proposed_by, body.reason)

    @app.get("/new-ledgers/{new_id}")
    def get_new_ledger(new_id: int):
        return svc.new_ledger(new_id)

    @app.post("/new-ledgers/{new_id}/approve")
    def approve_new_ledger(new_id: int, body: ApproveNewLedgerIn):
        return svc.approve_new_ledger(new_id, body.reviewer, body.name, body.group, body.details)

    @app.post("/new-ledgers/{new_id}/reject")
    def reject_new_ledger(new_id: int, body: RejectNewLedgerIn):
        return svc.reject_new_ledger(new_id, body.reviewer, body.reason)

    @app.get("/batches/{batch_id}/checks")
    def get_checks(batch_id: int):
        return svc.checks(batch_id)

    @app.get("/batches/{batch_id}/tally.xml")
    def get_tally_xml(batch_id: int, target: str = Query("shadow", pattern="^(shadow|live)$")):
        return Response(svc.tally_xml(batch_id, target), media_type="application/xml")

    @app.post("/batches/{batch_id}/post-shadow")
    def post_shadow(batch_id: int):
        return svc.post_shadow(batch_id)

    @app.post("/batches/{batch_id}/approve")
    def approve(batch_id: int, body: ApproveIn):
        return svc.approve(batch_id, body.reviewer)

    @app.post("/batches/{batch_id}/post-live")
    def post_live(batch_id: int, body: PostLiveIn):
        return svc.post_live(batch_id, body.reviewer, body.confirm)

    # ---- teaching memory and the agent
    @app.get("/companies/{company_id}/rules")
    def get_rules(company_id: int):
        return svc.rules(company_id)

    @app.post("/companies/{company_id}/rules/forget")
    def forget_rule(company_id: int, body: ForgetRuleIn):
        return svc.forget_rule(company_id, body.key, body.drcr, body.reviewer)

    @app.get("/companies/{company_id}/teach/export")
    def export_finetune(company_id: int, bank_ledger: str):
        return Response(svc.export_finetune(company_id, bank_ledger), media_type="application/jsonl")

    @app.get("/teach/tool-examples")
    def tool_examples():
        return [{"task": e.task, "steps": e.steps, "answer": e.answer} for e in svc.tool_examples]

    @app.post("/companies/{company_id}/ask")
    def ask(company_id: int, body: AskIn):
        return svc.ask(company_id, body.question)

    @app.post("/companies/{company_id}/chat/warm-up", status_code=202)
    def chat_warm_up(company_id: int, background: BackgroundTasks):
        svc.company(company_id)
        background.add_task(svc.chat_warm_up, company_id)  # the model reads the fixed prompt in the background
        return {"started": True}

    @app.post("/companies/{company_id}/chat")
    def chat(company_id: int, body: ChatIn):
        return svc.chat(company_id, body.question, [t.model_dump() for t in body.history])

    # ---- audit log
    @app.get("/audit")
    def audit(limit: int = Query(100, ge=1, le=1000), offset: int = Query(0, ge=0)):
        return svc.audit.entries(limit, offset)

    @app.get("/audit/verify")
    def audit_verify():
        ok, problems = svc.audit.verify()
        return {"ok": ok, "problems": problems}

    return app
