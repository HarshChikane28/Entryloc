"""Local HTTP API for the frontend. Run it with `python -m ca_ai serve`: it listens on 127.0.0.1 only.

Interactive docs: http://127.0.0.1:8765/docs · contract: docs/API.md
"""
from __future__ import annotations

from pathlib import Path

from fastapi import BackgroundTasks, FastAPI, File, Form, Query, Request, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, Field

from . import __version__
from .api_common import Signed
from .api_journals import create_router as journal_router
from .api_recon import create_router as recon_router
from .auth import CURRENT_USER, KEY_PREFIX, AuthError, _token_hash
from .config import Settings
from .ledgers import Ledger, LedgerFileError, read_ledgers
from .service import Service, WorkflowError
from .tables import TableError

# The frontend runs on this PC too: a Tauri window or a local dev server.
LOCAL_ORIGINS = r"^(https?://(localhost|127\.0\.0\.1)(:\d+)?|tauri://localhost|https?://tauri\.localhost)$"


# Open without signing in: the sign-in screens need these. Everything else needs a signed-in user.
# Audit mode and reconciliation are for the signed-in app only: access keys (the Claude plugin) can't reach them, even to read.
AGENT_ONLY_PREFIXES = ("/journal-testing", "/reconciliations")
PUBLIC_PATHS = {"/health", "/auth/status", "/auth/setup", "/auth/login", "/docs", "/openapi.json", "/docs/oauth2-redirect"}


class SetupIn(BaseModel):
    username: str
    display_name: str
    password: str


class LoginIn(BaseModel):
    username: str
    password: str


class NewUserIn(BaseModel):
    username: str
    display_name: str
    password: str


class ResetPasswordIn(BaseModel):
    new_password: str


class PasswordIn(BaseModel):
    old_password: str
    new_password: str


class CompanyIn(BaseModel):
    name: str
    software: str = Field("tally", description="tally or quickbooks")
    tally_company: str | None = Field(None, description="Company name in Tally, or in QuickBooks (default: same as name)")
    shadow_company: str | None = Field(None, description="Shadow copy in Tally (default: '<tally_company> (Shadow)')")
    quickbooks_realm: str | None = Field(None, description="The QuickBooks company id, for a QuickBooks client")


class NumberingIn(Signed):
    voucher_numbering: str = Field(..., description="next_free or batch_pattern (both built)")
    reviewer: str = ""


class LedgerIn(BaseModel):
    name: str
    group: str = ""


class QuickBooksAddressIn(BaseModel):
    address: str


class LedgersIn(BaseModel):
    ledgers: list[LedgerIn]


class ReviewIn(Signed):
    ledger: str
    reviewer: str = ""
    note: str = ""


class ApproveIn(Signed):
    reviewer: str = ""


class PostLiveIn(Signed):
    reviewer: str = ""
    confirm: bool = False


class ForgetRuleIn(Signed):
    key: str
    drcr: str
    reviewer: str = ""


class NewLedgerIn(BaseModel):
    name: str
    group: str = Field(..., description="One of Tally's groups, e.g. Sundry Creditors")
    details: dict = Field(default_factory=dict, description="Optional: gstin, gst_registration_type, pan, address "
                          "(list of lines), state, country, pincode, bank_holder, bank_account, bank_ifsc, bank_name, bank_branch")
    proposed_by: str
    reason: str = ""


class LineNewLedgerIn(Signed):
    name: str
    group: str
    details: dict = Field(default_factory=dict)
    reviewer: str = ""
    note: str = ""


class ApproveNewLedgerIn(Signed):
    reviewer: str = ""
    name: str | None = Field(None, description="Correct the proposed name")
    group: str | None = Field(None, description="Correct the proposed group")
    details: dict | None = Field(None, description="Replace the proposed details")


class RejectNewLedgerIn(Signed):
    reviewer: str = ""
    reason: str = ""


class ModelIn(Signed):
    provider: str = Field(description="ollama, or openai for any OpenAI-style server on this PC")
    url: str | None = Field(None, description="The server's address on this PC (default: the provider's usual one)")
    model: str = Field(min_length=1, max_length=200)
    reviewer: str = ""


class ModelCheckIn(BaseModel):
    provider: str | None = Field(None, description="Leave out to check the model in use now")
    url: str | None = None
    model: str | None = None


class ReviewerIn(Signed):
    reviewer: str = ""


class KeyIn(BaseModel):
    name: str = Field(min_length=1, max_length=60)
    save_for_plugin: bool = False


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

    @app.exception_handler(AuthError)
    def auth_error(_request, exc: AuthError):
        return JSONResponse(status_code=exc.status, content={"detail": exc.message, "problems": []})

    def _token(request: Request) -> str | None:
        header = request.headers.get("authorization", "")
        return header[7:].strip() if header.lower().startswith("bearer ") else None

    @app.middleware("http")
    async def require_sign_in(request: Request, call_next):
        """Every request except the sign-in screens' needs a signed-in user. The user is kept for the request,
        so what it does is recorded under their name."""
        if request.method == "OPTIONS" or request.url.path in PUBLIC_PATHS:
            return await call_next(request)
        token = _token(request)
        via_key = bool(token) and token.startswith(KEY_PREFIX)
        user = svc.users.user_for_key(token) if via_key else svc.users.user_for(token)
        request.state.via_key = via_key and user is not None
        if user is not None and via_key and request.url.path.startswith(AGENT_ONLY_PREFIXES):
            return JSONResponse(status_code=403, content={
                "detail": "Audit mode and reconciliation are available in the Entryloc app only.", "problems": []})
        if user is not None and via_key and request.method != "GET":
            return JSONResponse(status_code=403, content={
                "detail": "Access keys can only read. Sign in to the app to make changes.", "problems": []})
        if user is None:
            return JSONResponse(status_code=401, content={
                "detail": "Sign in to Entryloc first." if svc.users.count() else "Create the first user to start.",
                "problems": []})
        reset = CURRENT_USER.set(user)
        try:
            return await call_next(request)
        finally:
            CURRENT_USER.reset(reset)

    # ---- signing in (users live on this PC only)
    @app.get("/auth/status")
    def auth_status(request: Request):
        user = svc.users.user_for(_token(request))
        return {"has_users": svc.users.count() > 0, "user": user.public() if user else None}

    @app.post("/auth/setup", status_code=201)
    def auth_setup(body: SetupIn):
        """Creates the first user. Only works while there are no users at all."""
        if svc.users.count() > 0:
            raise AuthError("Entryloc already has users: sign in, then add more users from your account menu.", 409)
        user = svc.users.create(body.username, body.display_name, body.password, created_by=None)
        svc.audit.append(f"user:{user.username}", "user_created", {"user": user.public(), "first_user": True})
        token, user = svc.users.login(body.username, body.password)
        return {"token": token, "user": user.public()}

    @app.post("/auth/login")
    def auth_login(body: LoginIn):
        try:
            token, user = svc.users.login(body.username, body.password)
        except AuthError as e:
            svc.audit.append("system", "sign_in_failed", {"username": (body.username or "")[:40], "reason": e.message})
            raise
        svc.audit.append(f"user:{user.username}", "signed_in", {"user": user.public()})
        return {"token": token, "user": user.public()}

    @app.post("/auth/logout")
    def auth_logout(request: Request):
        user = CURRENT_USER.get()
        svc.users.logout(_token(request))
        svc.audit.append(f"user:{user.username}", "signed_out", {})
        return {"signed_out": True}

    @app.get("/users")
    def list_users():
        return svc.users.list()

    @app.post("/users", status_code=201)
    def add_user(body: NewUserIn):
        me = CURRENT_USER.get()
        user = svc.users.create(body.username, body.display_name, body.password, created_by=me.username)
        svc.audit.append(f"user:{me.username}", "user_created", {"user": user.public()})
        return user.public()

    @app.post("/users/me/password")
    def change_password(body: PasswordIn):
        me = CURRENT_USER.get()
        svc.users.change_password(me, body.old_password, body.new_password)
        svc.audit.append(f"user:{me.username}", "password_changed", {})
        return {"changed": True, "note": "Sign in again with the new password."}

    @app.post("/users/{username}/password")
    def reset_password(username: str, body: ResetPasswordIn):
        """A colleague who forgot their password gets a new one from another signed-in user (recorded)."""
        me = CURRENT_USER.get()
        if username.strip().lower() == me.username.lower():
            raise AuthError("To change your own password, use Change password (it asks for the current one).", 400)
        svc.users.set_password(username, body.new_password)
        svc.audit.append(f"user:{me.username}", "password_reset", {"username": username, "by": me.username})
        return {"reset": True, "note": f"{username} signs in with the new password and can change it."}

    # ---- access keys for connected tools (read-only; managed only from a signed-in session)
    def _plugin_key_file():
        from .quickbooks import home_dir
        return home_dir() / "claude-plugin-key"

    def _session_only(request: Request) -> None:
        if getattr(request.state, "via_key", False):
            raise AuthError("Access keys can only read. Sign in to the app to make changes.", 403)

    @app.get("/users/me/keys")
    def list_keys(request: Request):
        _session_only(request)
        return svc.users.list_keys(CURRENT_USER.get())

    @app.post("/users/me/keys", status_code=201)
    def create_key(request: Request, body: KeyIn):
        _session_only(request)
        me = CURRENT_USER.get()
        key, row = svc.users.create_key(me, body.name)
        saved_to = None
        if body.save_for_plugin:
            path = _plugin_key_file()
            try:
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(key, encoding="utf-8")
            except OSError as e:
                svc.users.revoke_key(me, row["id"])
                raise AuthError(f"Couldn't save the key for the plugin ({e.strerror or 'file error'}).", 500)
            saved_to = str(path)
        svc.audit.append(f"user:{me.username}", "key_created",
                         {"key_id": row["id"], "name": row["name"], "saved_for_plugin": bool(saved_to)})
        return {"key": key, "id": row["id"], "name": row["name"], "saved_to": saved_to}

    @app.delete("/users/me/keys/{key_id}")
    def revoke_key(request: Request, key_id: int):
        _session_only(request)
        me = CURRENT_USER.get()
        key_hash = svc.users.revoke_key(me, key_id)
        removed_file = False
        path = _plugin_key_file()
        try:
            if path.is_file() and _token_hash(path.read_text(encoding="utf-8").strip()) == key_hash:
                path.unlink()
                removed_file = True
        except OSError:
            pass
        svc.audit.append(f"user:{me.username}", "key_revoked", {"key_id": key_id, "plugin_file_removed": removed_file})
        return {"revoked": True, "plugin_file_removed": removed_file}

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
    def list_companies(software: str | None = Query(None, pattern="^(tally|quickbooks)$")):
        return svc.list_companies(software)

    @app.post("/companies", status_code=201)
    def create_company(body: CompanyIn):
        return svc.create_company(body.name, body.tally_company, body.shadow_company, body.software,
                                  body.quickbooks_realm, actor=f"user:{CURRENT_USER.get().username}")

    @app.get("/quickbooks/connections")
    def quickbooks_connections():
        return svc.quickbooks_connections()

    @app.get("/companies/{company_id}")
    def get_company(company_id: int):
        return svc.company(company_id)

    @app.put("/companies/{company_id}/voucher-numbering")
    def set_voucher_numbering(company_id: int, body: NumberingIn):
        return svc.set_voucher_numbering(company_id, body.voucher_numbering, body.reviewer)

    @app.get("/tally/companies")
    def tally_companies():
        return svc.loaded_companies()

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
        except (TableError, LedgerFileError) as e:
            raise WorkflowError(str(e)) from None
        return svc.set_ledgers(company_id, ledgers, source=f"file {file.filename}")

    @app.post("/quickbooks/connect")
    def quickbooks_connect():
        return svc.start_quickbooks_connect(actor=f"ca:{CURRENT_USER.get().display_name}")

    @app.get("/quickbooks/connect")
    def quickbooks_connect_status():
        return svc.quickbooks_connect_status()

    @app.post("/quickbooks/connect/finish")
    def quickbooks_connect_finish(body: QuickBooksAddressIn):
        return svc.finish_quickbooks_connect(body.address, actor=f"ca:{CURRENT_USER.get().display_name}")

    @app.delete("/quickbooks/connections/{realm_id}")
    def quickbooks_disconnect(realm_id: str):
        return svc.disconnect_quickbooks(realm_id, actor=f"ca:{CURRENT_USER.get().display_name}")

    @app.post("/companies/{company_id}/ledgers/sync")
    def sync_ledgers(company_id: int):
        return svc.sync_ledgers(company_id)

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
        return svc.post_shadow(batch_id, actor=f"ca:{CURRENT_USER.get().display_name}")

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

    app.include_router(journal_router(svc))
    app.include_router(recon_router(svc))

    # ---- audit log
    @app.get("/audit")
    def audit(request: Request, limit: int = Query(100, ge=1, le=1000), offset: int = Query(0, ge=0)):
        entries = svc.audit.entries(limit, offset)
        if getattr(request.state, "via_key", False):
            # Access keys never read ledger-derived content: audit-mode and reconciliation entries keep their action and
            # run id, but not their details (client names, amounts, AI explanation text).
            entries = [{**e, "details": {"run_id": (e.get("details") or {}).get("run_id"), "hidden": True}}
                       if str(e.get("action", "")).startswith(("jt_", "recon_")) else e for e in entries]
        return entries

    @app.get("/audit/verify")
    def audit_verify():
        ok, problems = svc.audit.verify()
        return {"ok": ok, "problems": problems}

    return app
