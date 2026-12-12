"""The Container Control Tower API (FastAPI). Local use only: no login, bound to 127.0.0.1.

Start:  python -m api            (or: uvicorn api.main:create_app --factory --host 127.0.0.1)

Endpoints
  POST /files/upload          check, parse, load and re-validate EDI files
  GET  /issues                validation issues (filters, counts incl. a real warnings count)
  GET  /risk                  risk scores + top-3 SHAP reasons (for reviewers)
  POST /agent/email           start the agent on a customer email (returns at once)
  POST /agent/risk-alert      start the agent on one container's risk alert
  GET  /approvals             the approval queue, one status at a time
  GET  /approvals/{id}        one draft with everything a reviewer needs (also used to poll)
  POST /approvals/{id}        approve / edit / reject
  GET  /meta                  data-as-of time and counts
"""


import logging
import threading
from collections.abc import Callable
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Annotated, Literal

from fastapi import Depends, FastAPI, File, HTTPException, Query, Request, UploadFile
from fastapi import Path as PathParam
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from agent import decisions
from agent.decisions import DecisionError, create_processing, sweep_processing
from agent.llm import UnavailableLLM, get_llm
from agent.rag import search_rules
from api import repo, uploads
from api.runner import AgentRunner, make_executor
from api.schemas import (
    Accepted,
    ApprovalDetail,
    ApprovalsResponse,
    DecisionRequest,
    DecisionResult,
    EmailRequest,
    FileResult,
    IssuesResponse,
    Meta,
    RiskAlertRequest,
    RiskResponse,
    UploadResponse,
)
from core import db
from core.models import ParseFailure
from core.policy import load_policy
from ml.score import score_live
from ml.train import MODEL_DIR

log = logging.getLogger("api")
ALLOWED_ORIGINS = ["http://localhost:8501", "http://127.0.0.1:8501"]  # the Streamlit app


def create_app(
    *,
    conn_factory: Callable | None = None,
    llm=None,
    executor=None,
    search: Callable | None = None,
    policy: dict | None = None,
    model_dir: Path | None = None,
    risk_refresher: Callable | None = None,
    sweep_at_start: bool = True,
) -> FastAPI:
    policy = policy or load_policy()
    cfg = policy["api"]
    conn_factory = conn_factory or db.connect
    model_dir = Path(model_dir) if model_dir else MODEL_DIR
    llm = llm if llm is not None else get_llm()
    search = search or search_rules
    executor = executor or make_executor(int(cfg["agent_workers"]))
    refresh = risk_refresher or score_live
    runner = AgentRunner(executor, conn_factory, llm, policy, search, model_dir)
    upload_lock = threading.Lock()  # one upload changes the database at a time

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        if sweep_at_start:  # nothing can still be running: stale 'processing' rows were lost
            with conn_factory() as conn:
                n = sweep_processing(conn)
            if n:
                log.warning("%d agent run(s) were interrupted by a restart", n)
        yield
        executor.shutdown(wait=False)

    app = FastAPI(title="Container Control Tower API", version="1.0", lifespan=lifespan)
    app.add_middleware(CORSMiddleware, allow_origins=ALLOWED_ORIGINS, allow_credentials=False,
                       allow_methods=["GET", "POST"], allow_headers=["Content-Type"])
    app.state.runner = runner

    @app.middleware("http")
    async def limit_request_size(request: Request, call_next):
        """Refuse an absurdly large upload before it is read at all."""
        limit = int(cfg["max_upload_bytes"]) * int(cfg["max_upload_files"]) + 65536
        length = request.headers.get("content-length")
        if length and length.isdigit() and int(length) > limit:
            return JSONResponse({"detail": "the request is too large"}, status_code=413)
        return await call_next(request)

    @app.exception_handler(RequestValidationError)
    async def bad_request(request: Request, exc: RequestValidationError):
        # Only the place and the message: never echo the submitted values back.
        problems = [{"where": ".".join(str(p) for p in e["loc"]), "message": e["msg"]}
                    for e in exc.errors()]
        return JSONResponse({"detail": "invalid request", "problems": problems}, status_code=422)

    @app.exception_handler(Exception)
    async def unexpected(request: Request, exc: Exception):
        log.error("unhandled %s on %s %s", type(exc).__name__, request.method, request.url.path)
        return JSONResponse({"detail": "internal error"}, status_code=500)

    def get_conn():
        conn = conn_factory()
        try:
            yield conn
        finally:
            conn.close()

    Conn = Annotated[object, Depends(get_conn)]

    def capacity_check(conn) -> None:
        sweep_processing(conn, float(cfg["processing_timeout_seconds"]))  # free stuck slots
        busy = conn.execute("SELECT count(*) FROM drafts WHERE status = 'processing'").fetchone()[0]
        if busy >= int(cfg["max_processing"]):
            raise HTTPException(429, "the agent is busy: too many runs are in progress")

    # ---------------------------------------------------------------- meta
    @app.get("/meta", response_model=Meta)
    def get_meta(conn: Conn):
        out = repo.meta(conn, model_dir, not isinstance(llm, UnavailableLLM))
        out.update(max_upload_bytes=int(cfg["max_upload_bytes"]),
                   max_upload_files=int(cfg["max_upload_files"]))
        return out

    # ---------------------------------------------------------------- issues
    @app.get("/issues", response_model=IssuesResponse)
    def get_issues(
        conn: Conn,
        rule: Annotated[list[str] | None, Query(max_length=10)] = None,
        severity: Literal["error", "warning"] | None = None,
        container: Annotated[str | None, Query(pattern=r"^[A-Za-z0-9]{1,11}$")] = None,
        source_file: Annotated[str | None, Query(max_length=100)] = None,
        limit: Annotated[int, Query(ge=1, le=500)] = 100,
        offset: Annotated[int, Query(ge=0)] = 0,
    ):
        if rule and any(not r.isalnum() or len(r) > 6 for r in rule):
            raise HTTPException(422, "rule must be like R1, R7 or PARSE")
        items, matching = repo.list_issues(conn, rule, severity, container, source_file,
                                           limit, offset)
        return {"data_as_of": repo.data_as_of(conn), "items": items, "matching": matching,
                "counts": repo.issue_counts(conn), "limit": limit, "offset": offset}

    # ---------------------------------------------------------------- risk
    @app.get("/risk", response_model=RiskResponse)
    def get_risk(
        conn: Conn,
        band: Literal["lower than usual", "about usual", "higher than usual"] | None = None,
        customer: Annotated[str | None, Query(max_length=80)] = None,
        container: Annotated[str | None, Query(pattern=r"^[A-Za-z0-9]{1,11}$")] = None,
        min_score: Annotated[float | None, Query(ge=0, le=1)] = None,
        limit: Annotated[int, Query(ge=1, le=500)] = 100,
        offset: Annotated[int, Query(ge=0)] = 0,
    ):
        items, matching = repo.list_risk(conn, policy, model_dir, band, customer, container,
                                         min_score, limit, offset)
        return {"data_as_of": repo.data_as_of(conn), "items": items, "matching": matching,
                "limit": limit, "offset": offset}

    # ---------------------------------------------------------------- agent
    @app.post("/agent/email", response_model=Accepted, status_code=202)
    def post_email(body: EmailRequest, conn: Conn):
        if len(body.email) > int(cfg["max_email_chars"]):
            raise HTTPException(
                422, f"the email is longer than {cfg['max_email_chars']} characters")
        capacity_check(conn)
        draft_id = create_processing(conn, trigger="email", email_text=body.email)
        runner.submit_email(draft_id, body.email)
        return {"id": draft_id, "status": "processing"}

    @app.post("/agent/risk-alert", response_model=Accepted, status_code=202)
    def post_risk_alert(body: RiskAlertRequest, conn: Conn):
        if conn.execute("SELECT 1 FROM risk_scores WHERE container_no = %s",
                        (body.container_no,)).fetchone() is None:
            raise HTTPException(404, "no risk score for this container (only imports still in "
                                     "the yard, past their prediction moment, are scored)")
        ended = repo.free_time_ended(conn, policy, body.container_no)
        if ended is not None:
            raise HTTPException(409, f"free time for {body.container_no} already ended on "
                                     f"{ended}, so no risk alert is drafted (an alert is only for "
                                     "containers still within free time)")
        capacity_check(conn)
        draft_id = create_processing(conn, trigger="risk_alert", email_text=None,
                                     containers=[body.container_no])
        runner.submit_alert(draft_id, body.container_no)
        return {"id": draft_id, "status": "processing"}

    # ---------------------------------------------------------------- approvals
    @app.get("/approvals", response_model=ApprovalsResponse)
    def get_approvals(
        conn: Conn,
        status: Literal["processing", "needs_human", "pending", "approved", "edited",
                        "rejected"] | None = None,
        limit: Annotated[int, Query(ge=1, le=200)] = 50,
        offset: Annotated[int, Query(ge=0)] = 0,
    ):
        sweep_processing(conn, float(cfg["processing_timeout_seconds"]))
        items, matching = repo.list_approvals(conn, status, limit, offset)
        return {"data_as_of": repo.data_as_of(conn), "items": items, "matching": matching,
                "limit": limit, "offset": offset}

    @app.get("/approvals/{draft_id}", response_model=ApprovalDetail)
    def get_approval(draft_id: Annotated[int, PathParam(ge=1)], conn: Conn):
        sweep_processing(conn, float(cfg["processing_timeout_seconds"]))
        detail = repo.approval_detail(conn, draft_id)
        if detail is None:
            raise HTTPException(404, f"draft {draft_id} does not exist")
        return detail

    @app.post("/approvals/{draft_id}", response_model=DecisionResult)
    def post_decision(draft_id: Annotated[int, PathParam(ge=1)], body: DecisionRequest, conn: Conn):
        try:
            row = decisions.log_decision(conn, draft_id, body.decision, body.reviewer_note,
                                         body.edited_text)
        except DecisionError as exc:
            status = {"not_found": 404, "invalid": 422}.get(exc.code, 409)
            raise HTTPException(status, str(exc)) from None
        return {"id": row["id"], "status": row["status"], "reviewer_note": row["reviewer_note"],
                "final_text": row["final_text"]}

    # ---------------------------------------------------------------- upload
    @app.post("/files/upload", response_model=UploadResponse)
    def upload(conn: Conn, files: Annotated[list[UploadFile], File()], replace: bool = False):
        if not files:
            raise HTTPException(422, "no files were sent")
        if len(files) > int(cfg["max_upload_files"]):
            raise HTTPException(413, f"at most {cfg['max_upload_files']} files per upload")
        results: list[FileResult] = []
        accepted: list[uploads.Accepted] = []
        seen: set[str] = set()
        for f in files:
            shown = uploads.display_name(f.filename)
            try:
                name = uploads.sanitize_filename(f.filename)
                shown = name
                if name in seen:
                    raise uploads.BadUpload("the same name appears twice in this upload", 409)
                seen.add(name)
                data = uploads.read_limited(f.file, int(cfg["max_upload_bytes"]))
                text = uploads.decode_text(data)
                if not uploads.looks_like_edi(text):
                    raise uploads.BadUpload("not an EDI file: it must start with UNB "
                                            "(optionally after a UNA line)")
                received = uploads.received_at_from_unb(text)
                digest = uploads.sha256_hex(data)
                row = conn.execute("SELECT content_sha256 FROM edi_files WHERE filename = %s",
                                   (name,)).fetchone()
                if row and row[0] == digest:
                    results.append(FileResult(filename=name, status="unchanged", http_status=200,
                                              reason="the same file is already loaded",
                                              received_at=received))
                    continue
                if row and not replace:
                    results.append(FileResult(
                        filename=name, status="conflict", http_status=409,
                        reason="a file with this name but different content is already loaded; "
                               "send it again with replace=true to replace it"))
                    continue
                parsed = uploads.parse_upload(name, text)
                if row and isinstance(parsed, ParseFailure):
                    raise uploads.BadUpload(
                        "the new file cannot be parsed, so the old one was kept: " + parsed.message)
                accepted.append(uploads.Accepted(name, text, digest, received, parsed,
                                                 replaces=row is not None))
            except uploads.BadUpload as exc:
                results.append(FileResult(filename=shown, status="rejected",
                                          http_status=exc.status, reason=exc.reason))

        before = repo.data_as_of(conn)
        refreshed = False
        if accepted:
            with upload_lock:
                try:
                    uploads.apply_files(conn, accepted, policy)
                except Exception as exc:  # noqa: BLE001 - rolled back: the old data is intact
                    log.error("upload failed and was rolled back: %s", type(exc).__name__)
                    raise HTTPException(500, "the upload failed and nothing was changed") from None
            try:
                refresh(conn, policy, model_dir)
                refreshed = True
            except Exception as exc:  # noqa: BLE001 - scores are optional, data is already in
                log.warning("risk scores were not refreshed: %s", type(exc).__name__)
        for item in accepted:
            by_rule = dict(conn.execute(
                "SELECT rule_id, count(*) FROM issues WHERE source_file = %s GROUP BY rule_id "
                "ORDER BY rule_id", (item.name,)).fetchall())
            failed = isinstance(item.parsed, ParseFailure)
            results.append(FileResult(
                filename=item.name, status="rejected" if failed else (
                    "replaced" if item.replaces else "loaded"),
                http_status=422 if failed else 200,
                reason=("the file could not be parsed and was logged as a PARSE issue: "
                        + item.parsed.message) if failed else None,
                message_type=None if failed else item.parsed.message_type,
                events=None if failed else len(item.parsed.events),
                containers=None if failed else len(item.parsed.containers),
                received_at=item.received_at, issues_by_rule=by_rule))
        counts = repo.issue_counts(conn)
        ok_codes = [r.http_status for r in results]
        response = UploadResponse(
            ok=all(c == 200 for c in ok_codes),
            applied=sum(r.status in ("loaded", "replaced") for r in results),
            data_as_of_before=before, data_as_of_after=repo.data_as_of(conn),
            issues_total=counts["total"], issues_by_rule=counts["by_rule"],
            risk_refreshed=refreshed, results=results)
        if results and all(c != 200 for c in ok_codes):  # nothing at all was accepted
            return JSONResponse(response.model_dump(mode="json"), status_code=ok_codes[0])
        return response

    return app
