"""FastAPI application for T.R.A.G.S.

The server is localhost-only and offline by default: no accounts, no
telemetry and no remote network calls.  The only optional outbound request is
to a model server bound to loopback (for AI proposals) when the user triggers
one; it is never contacted implicitly and nothing is downloaded.
"""

from __future__ import annotations

import logging
import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional, Set

from fastapi import Body, Depends, FastAPI, File, Form, Request, UploadFile
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, Response
from pydantic import BaseModel
from sqlalchemy.orm import Session
from starlette.exceptions import HTTPException as StarletteHTTPException

from . import PHASE, __version__
from .config import (
    ALLOWED_HOSTS,
    DEFAULT_ARABIC_PROFILE,
    DEFAULT_LLM_BASE_URL,
    DEFAULT_LLM_MODEL,
    DEFAULT_LLM_MODEL_PATH,
    DEFAULT_LLM_TIMEOUT_SECONDS,
    DEFAULT_QA_THRESHOLDS,
    DEFAULT_RETRIEVAL_SETTINGS,
    MAX_SEGMENT_CHARS,
    MAX_STYLE_DOC_BYTES,
    MAX_UPLOAD_BYTES,
    AppPaths,
    resolve_home,
)
from .db import create_all, default_project, make_engine, make_session_factory
from .qa.engine import rule_catalog
from .rag import index as rag_index
from .services import agent_service
from .services import documents as documents_service
from .services import export_service
from .services import importer
from .services import llm_service
from .services import projects as projects_service
from .services import qa_service
from .services import report_service
from .services import retrieval_service
from .services import settings_service
from .services import style_service
from .services import term_service
from .services import tm_service
from .services.errors import NotFoundError, ServiceError, ValidationError

logger = logging.getLogger("trags.app")
access_logger = logging.getLogger("trags.access")

_LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "[::1]", "::1", "testserver"}
_LOCAL_ORIGIN_HOSTS = {"127.0.0.1", "localhost", "[::1]", "::1"}
_FRONTEND_CSP = (
    "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
    "img-src 'self' data:; font-src 'self'; connect-src 'self'; object-src 'none'; "
    "base-uri 'none'; frame-ancestors 'none'"
)


# ---------------------------------------------------------------------------
# Request bodies.  Field types are deliberately loose (Any) so the service
# layer produces consistent, sanitized validation messages for every case.


class ProjectCreateBody(BaseModel):
    name: Any = None
    source_locale: Any = "en"
    target_locale: Any = "ar"
    client: Any = None
    domain: Any = None
    arabic_profile: Any = None
    qa_thresholds: Any = None
    offline_locked: Any = True


class ProjectUpdateBody(BaseModel):
    name: Any = None
    source_locale: Any = None
    target_locale: Any = None
    client: Any = None
    domain: Any = None
    arabic_profile: Any = None
    qa_thresholds: Any = None
    offline_locked: Any = None


class EditBody(BaseModel):
    base_version: Any = None
    target_tokens: Any = None


class ApproveBody(BaseModel):
    base_version: Any = None


class DismissBody(BaseModel):
    rule_id: Any = None
    fingerprint: Any = None
    reason: Any = None


class ReportBody(BaseModel):
    kind: Any = None


class TmUnitBody(BaseModel):
    source_text: Any = None
    target_text: Any = None
    source_locale: Any = None
    target_locale: Any = None
    client: Any = None
    domain: Any = None
    project_id: Any = None
    approved: Any = None
    note: Any = None
    origin: Any = None


class TmLookupBody(BaseModel):
    source_text: Any = None
    source_locale: Any = "en"
    target_locale: Any = "ar"
    project_id: Any = None
    client: Any = None
    domain: Any = None
    limit: Any = 20
    min_score: Any = None


class TermBody(BaseModel):
    source_term: Any = None
    target_term: Any = None
    source_locale: Any = None
    target_locale: Any = None
    client: Any = None
    domain: Any = None
    project_id: Any = None
    approved: Any = None
    forbidden: Any = None
    case_sensitive: Any = None
    note: Any = None


class TermCheckBody(BaseModel):
    source_text: Any = None
    target_text: Any = None
    source_locale: Any = "en"
    target_locale: Any = "ar"
    project_id: Any = None
    client: Any = None
    domain: Any = None


class ProposalGenerateBody(BaseModel):
    refresh_retrieval: Any = None
    max_tokens: Any = None
    draft_tokens: Any = None


class ProposalAcceptBody(BaseModel):
    base_version: Any = None


class AiChatBody(BaseModel):
    messages: Any = None
    max_tokens: Any = None


async def _read_upload(
    file: UploadFile, max_bytes: int = MAX_UPLOAD_BYTES, label: str = "File"
) -> bytes:
    chunks: List[bytes] = []
    total = 0
    while True:
        chunk = await file.read(1024 * 1024)
        if not chunk:
            break
        total += len(chunk)
        if total > max_bytes:
            await file.close()
            raise ValidationError(
                "%s exceeds the %d MB upload limit." % (label, max_bytes // (1024 * 1024)),
                code="file_too_large",
            )
        chunks.append(chunk)
    await file.close()
    return b"".join(chunks)


def _form_int(value: Optional[str], field: str) -> Optional[int]:
    if value is None:
        return None
    raw = str(value).strip()
    if raw == "":
        return None
    digits = raw[1:] if raw[:1] in ("+", "-") else raw
    if not digits.isdigit():
        raise ValidationError("%s must be an integer." % field)
    return int(raw)


def _hostname(host_header: str) -> str:
    host = (host_header or "").strip().lower()
    if not host:
        return ""
    if host.startswith("["):
        end = host.find("]")
        if end == -1:
            return host
        rest = host[end + 1 :]
        if rest == "" or (rest.startswith(":") and rest[1:].isdigit()):
            return host[: end + 1]
        return host
    if host.count(":") == 1:
        name, port = host.rsplit(":", 1)
        return name if port.isdigit() else host
    return host


def _json_safe(value: Any) -> Any:
    from fastapi.encoders import jsonable_encoder

    return jsonable_encoder(value)


def create_app(
    home: Optional[Path] = None,
    allowed_hosts: Optional[Set[str]] = None,
) -> FastAPI:
    """Create the local application.  Data lives under TRAGS_HOME."""
    paths = AppPaths(resolve_home(home))
    paths.ensure()
    engine = make_engine(paths.root)
    session_factory = make_session_factory(engine)
    create_all(engine)
    bootstrap = session_factory()
    try:
        default_project(bootstrap)
    finally:
        bootstrap.close()

    # Hosts allowed in the Host header (loopback names only by default).
    host_set = {h.lower() for h in (allowed_hosts if allowed_hosts is not None else _LOOPBACK_HOSTS)}

    @asynccontextmanager
    async def lifespan(application: FastAPI):
        yield
        engine.dispose()

    app = FastAPI(
        title="T.R.A.G.S",
        version=__version__,
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
        lifespan=lifespan,
    )
    app.state.paths = paths
    app.state.engine = engine
    app.state.session_factory = session_factory
    app.state.allowed_hosts = host_set
    # Tests may replace this with an httpx.MockTransport; None means the real
    # localhost HTTP client.
    app.state.llm_transport = None

    # ------------------------------------------------------------------ deps

    def get_session(request: Request) -> Iterator[Session]:
        session = request.app.state.session_factory()
        try:
            yield session
        finally:
            session.close()

    def paths_of(request: Request) -> AppPaths:
        return request.app.state.paths

    # -------------------------------------------------------------- middleware

    @app.middleware("http")
    async def local_guard(request: Request, call_next):
        hostname = _hostname(request.headers.get("host", ""))
        if hostname not in request.app.state.allowed_hosts:
            return JSONResponse(
                {"code": "invalid_host", "message": "T.R.A.G.S only accepts localhost requests."},
                status_code=400,
            )
        started = time.perf_counter()
        response = await call_next(request)
        elapsed_ms = (time.perf_counter() - started) * 1000.0
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Permissions-Policy"] = "camera=(), microphone=(), geolocation=()"
        if request.url.path == "/api" or request.url.path.startswith("/api/"):
            response.headers.setdefault("Cache-Control", "no-store")
        # Access logs carry method, path and status only: no query strings,
        # request bodies, headers or document text.
        access_logger.info(
            "%s %s -> %s (%.1f ms)", request.method, request.url.path, response.status_code, elapsed_ms
        )
        return response

    # -------------------------------------------------------- error handlers

    @app.exception_handler(ServiceError)
    async def _service_error(request: Request, exc: ServiceError):
        return JSONResponse(exc.payload(), status_code=exc.status_code)

    @app.exception_handler(RequestValidationError)
    async def _validation_error(request: Request, exc: RequestValidationError):
        errors = []
        for err in exc.errors():
            loc = err.get("loc", ())
            errors.append(
                {
                    "loc": [str(part) for part in loc],
                    "msg": str(err.get("msg", "Invalid value")),
                    "type": str(err.get("type", "value_error")),
                }
            )
        return JSONResponse(
            {"code": "validation_error", "message": "Invalid request.", "errors": errors},
            status_code=422,
        )

    @app.exception_handler(StarletteHTTPException)
    async def _http_error(request: Request, exc: StarletteHTTPException):
        detail = exc.detail if isinstance(exc.detail, str) else "Request failed"
        code = "not_found" if exc.status_code == 404 else "http_error"
        return JSONResponse(
            {"code": code, "message": detail},
            status_code=exc.status_code,
            headers=getattr(exc, "headers", None),
        )

    @app.exception_handler(Exception)
    async def _unhandled_error(request: Request, exc: Exception):
        # Log the exception class and path only; never messages or payloads.
        logger.error("unhandled error type=%s path=%s", type(exc).__name__, request.url.path)
        return JSONResponse(
            {
                "code": "internal_error",
                "message": "Unexpected server error. No document text was logged.",
            },
            status_code=500,
        )

    # ------------------------------------------------------------------ meta

    @app.get("/api/health")
    def health():
        return {"status": "ok", "name": "T.R.A.G.S", "version": __version__, "phase": PHASE}

    @app.get("/api/meta")
    def meta(db: Session = Depends(get_session)):
        return _json_safe(
            {
                "name": "T.R.A.G.S",
                "version": __version__,
                "phase": PHASE,
                "offline_locked": True,
                "features": {
                    "import_xliff": True,
                    "deterministic_qa": True,
                    "editor": True,
                    "reports": True,
                    "lossless_export": True,
                    "ai_agents": True,
                    "ai_chat": True,
                    "translation_memory": True,
                    "term_base": True,
                    "machine_translation": True,
                    "embeddings": True,
                    "term_qa": True,
                    "rag_retrieval": True,
                },
                "statuses": list(qa_service.STATUSES),
                "qa_filters": list(qa_service.QA_FILTERS),
                "scopes": list(qa_service.SCOPES),
                "qa_rules": rule_catalog(),
                "default_arabic_profile": dict(DEFAULT_ARABIC_PROFILE),
                "default_qa_thresholds": dict(DEFAULT_QA_THRESHOLDS),
                "default_retrieval_settings": dict(DEFAULT_RETRIEVAL_SETTINGS),
                "retrieval_settings": settings_service.get_retrieval_settings(db),
                "llm_settings": settings_service.public_llm_settings(db),
                "supported_formats": [
                    "XLIFF 1.2 (standard, SDL, memoQ and Memsource variants)",
                    "XLIFF 2.0",
                    "XLIFF 2.1",
                ],
                "unsupported_formats": [
                    "XLIFF 1.1",
                    "XLIFF 2.2 and newer",
                    ".xlz archives (extract the XLIFF first)",
                    "non-UTF-8 encodings",
                ],
                "max_upload_bytes": MAX_UPLOAD_BYTES,
                "max_segment_chars": MAX_SEGMENT_CHARS,
                "tag_policy": (
                    "Inline tags are opaque and protected: they can be repositioned within a "
                    "target segment, but never added, removed, duplicated or modified, and "
                    "moved tags must stay properly nested."
                ),
            }
        )

    # -------------------------------------------------------------- projects

    @app.get("/api/projects")
    def projects_list(db: Session = Depends(get_session)):
        return {"items": projects_service.list_projects(db)}

    @app.post("/api/projects", status_code=201)
    def projects_create(body: ProjectCreateBody, db: Session = Depends(get_session)):
        project = projects_service.create_project(db, body.model_dump())
        return JSONResponse(
            _json_safe({"project": projects_service.serialize_project(project, 0)}), status_code=201
        )

    @app.get("/api/projects/{project_id}")
    def projects_get(project_id: int, db: Session = Depends(get_session)):
        project = projects_service.get_project(db, project_id)
        documents = documents_service.list_documents(db, project)
        data = projects_service.serialize_project(project, len(documents))
        data["documents"] = documents
        return _json_safe({"project": data})

    @app.patch("/api/projects/{project_id}")
    def projects_update(project_id: int, body: ProjectUpdateBody, db: Session = Depends(get_session)):
        project = projects_service.get_project(db, project_id)
        payload = body.model_dump(exclude_unset=True)
        project = projects_service.update_project(db, project, payload)
        return _json_safe({"project": projects_service.serialize_project(project)})

    @app.get("/api/projects/{project_id}/documents")
    def projects_documents(project_id: int, db: Session = Depends(get_session)):
        project = projects_service.get_project(db, project_id)
        return _json_safe({"items": documents_service.list_documents(db, project)})

    @app.post("/api/projects/{project_id}/documents")
    async def projects_import(
        project_id: int,
        request: Request,
        file: UploadFile = File(...),
        db: Session = Depends(get_session),
    ):
        project = projects_service.get_project(db, project_id)
        chunks: List[bytes] = []
        total = 0
        while True:
            chunk = await file.read(1024 * 1024)
            if not chunk:
                break
            total += len(chunk)
            if total > MAX_UPLOAD_BYTES:
                await file.close()
                raise ValidationError(
                    "File exceeds the %d MB upload limit." % (MAX_UPLOAD_BYTES // (1024 * 1024)),
                    code="file_too_large",
                )
            chunks.append(chunk)
        await file.close()
        data = b"".join(chunks)
        document, created = importer.import_document(
            db, request.app.state.paths, project, file.filename or "upload.xliff", data
        )
        payload = {
            "created": created,
            "document": documents_service.serialize_document(db, document, project=project),
        }
        return JSONResponse(_json_safe(payload), status_code=201 if created else 200)

    # ------------------------------------------------------------- documents

    @app.get("/api/documents/{document_id}")
    def documents_get(document_id: int, db: Session = Depends(get_session)):
        document = documents_service.get_document(db, document_id)
        project = projects_service.get_project(db, document.project_id)
        data = documents_service.serialize_document(db, document, project=project)
        return _json_safe({"document": data})

    @app.get("/api/documents/{document_id}/segments")
    def documents_segments(
        document_id: int,
        scope: str = "all",
        status: Optional[str] = None,
        qa: str = "all",
        search: Optional[str] = None,
        page: int = 1,
        page_size: int = 50,
        include_tokens: bool = False,
        db: Session = Depends(get_session),
    ):
        document = documents_service.get_document(db, document_id)
        project = projects_service.get_project(db, document.project_id)
        data = qa_service.list_segments(
            db,
            document,
            project,
            scope=scope,
            status=status or None,
            qa_filter=qa or "all",
            search=search,
            page=page,
            page_size=page_size,
            include_tokens=include_tokens,
        )
        return _json_safe(data)

    @app.get("/api/documents/{document_id}/qa")
    def documents_qa(
        document_id: int,
        open_only: bool = False,
        severity: Optional[str] = None,
        rule_id: Optional[str] = None,
        dismissed: Optional[bool] = None,
        page: int = 1,
        page_size: int = 100,
        db: Session = Depends(get_session),
    ):
        document = documents_service.get_document(db, document_id)
        project = projects_service.get_project(db, document.project_id)
        result = qa_service.compute_document_qa(db, document, project)
        data = qa_service.search_issues(
            result,
            open_only=open_only,
            severity=severity or None,
            rule_id=rule_id or None,
            dismissed=dismissed,
            page=page,
            page_size=page_size,
        )
        return _json_safe(data)

    @app.get("/api/documents/{document_id}/audit")
    def documents_audit(
        document_id: int, page: int = 1, page_size: int = 50, db: Session = Depends(get_session)
    ):
        documents_service.get_document(db, document_id)
        return _json_safe(documents_service.list_audit(db, document_id, page=page, page_size=page_size))

    @app.get("/api/documents/{document_id}/exports")
    def documents_exports(document_id: int, db: Session = Depends(get_session)):
        documents_service.get_document(db, document_id)
        return _json_safe({"items": documents_service.list_exports(db, document_id)})

    @app.post("/api/documents/{document_id}/exports", status_code=201)
    def documents_export_create(
        document_id: int, request: Request, db: Session = Depends(get_session)
    ):
        document = documents_service.get_document(db, document_id)
        project = projects_service.get_project(db, document.project_id)
        record = export_service.export_document(db, request.app.state.paths, document, project)
        return JSONResponse(_json_safe({"export": documents_service.serialize_export(record)}), status_code=201)

    @app.get("/api/documents/{document_id}/reports")
    def documents_reports(document_id: int, db: Session = Depends(get_session)):
        documents_service.get_document(db, document_id)
        return _json_safe({"items": documents_service.list_reports(db, document_id)})

    @app.post("/api/documents/{document_id}/reports", status_code=201)
    def documents_report_create(
        document_id: int, body: ReportBody, request: Request, db: Session = Depends(get_session)
    ):
        document = documents_service.get_document(db, document_id)
        project = projects_service.get_project(db, document.project_id)
        kind = body.kind if isinstance(body.kind, str) else ""
        record = report_service.generate_report(db, request.app.state.paths, document, project, kind)
        return JSONResponse(_json_safe({"report": record}), status_code=201)

    # -------------------------------------------------------------- segments

    @app.get("/api/segments/{segment_id}")
    def segments_get(segment_id: int, db: Session = Depends(get_session)):
        segment = documents_service.get_segment(db, segment_id)
        document = documents_service.get_document(db, segment.document_id)
        project = projects_service.get_project(db, document.project_id)
        data = qa_service.get_segment_detail(db, document, segment, project)
        return _json_safe({"segment": data, "document_id": document.id})

    @app.put("/api/segments/{segment_id}")
    def segments_edit(segment_id: int, body: EditBody, db: Session = Depends(get_session)):
        segment = documents_service.get_segment(db, segment_id)
        document = documents_service.get_document(db, segment.document_id)
        project = projects_service.get_project(db, document.project_id)
        if not isinstance(body.base_version, int) or isinstance(body.base_version, bool):
            raise ValidationError("base_version must be an integer.", code="invalid_base_version")
        segment, changed = qa_service.edit_segment(
            db, document, segment, project, body.base_version, body.target_tokens
        )
        data = qa_service.get_segment_detail(db, document, segment, project)
        return _json_safe({"changed": changed, "segment": data})

    @app.post("/api/segments/{segment_id}/approve")
    def segments_approve(
        segment_id: int,
        request: Request,
        body: Optional[ApproveBody] = None,
        db: Session = Depends(get_session),
    ):
        segment = documents_service.get_segment(db, segment_id)
        document = documents_service.get_document(db, segment.document_id)
        project = projects_service.get_project(db, document.project_id)
        base_version = body.base_version if body is not None else None
        if base_version is not None and (
            not isinstance(base_version, int) or isinstance(base_version, bool)
        ):
            raise ValidationError("base_version must be an integer.", code="invalid_base_version")
        segment = qa_service.approve_segment(
            db, document, segment, project, base_version=base_version
        )
        data = qa_service.get_segment_detail(db, document, segment, project)
        return _json_safe({"segment": data})

    @app.post("/api/segments/{segment_id}/qa/dismiss")
    def segments_qa_dismiss(
        segment_id: int, body: DismissBody, db: Session = Depends(get_session)
    ):
        segment = documents_service.get_segment(db, segment_id)
        document = documents_service.get_document(db, segment.document_id)
        project = projects_service.get_project(db, document.project_id)
        if not isinstance(body.rule_id, str) or not body.rule_id or len(body.rule_id) > 80:
            raise ValidationError("rule_id is required.", code="invalid_rule_id")
        if not isinstance(body.fingerprint, str) or not body.fingerprint or len(body.fingerprint) > 64:
            raise ValidationError("fingerprint is required.", code="invalid_fingerprint")
        qa_service.dismiss_issue(
            db, document, segment, project, body.rule_id, body.fingerprint, body.reason
        )
        segment = documents_service.get_segment(db, segment_id)
        data = qa_service.get_segment_detail(db, document, segment, project)
        return _json_safe({"segment": data})

    # --------------------------------------------------- translation memory

    @app.get("/api/tm/units")
    def tm_units_list(
        project_id: Optional[int] = None,
        client: Optional[str] = None,
        domain: Optional[str] = None,
        source_locale: Optional[str] = None,
        target_locale: Optional[str] = None,
        approved: Optional[bool] = None,
        search: Optional[str] = None,
        page: int = 1,
        page_size: int = 50,
        db: Session = Depends(get_session),
    ):
        return _json_safe(
            tm_service.list_units(
                db,
                project_id=project_id,
                client=client,
                domain=domain,
                source_locale=source_locale,
                target_locale=target_locale,
                approved=approved,
                search=search,
                page=page,
                page_size=page_size,
            )
        )

    @app.post("/api/tm/units", status_code=201)
    def tm_units_create(body: TmUnitBody, db: Session = Depends(get_session)):
        unit = tm_service.create_unit(db, body.model_dump(exclude_unset=True))
        return JSONResponse(_json_safe({"unit": tm_service.serialize_unit(unit)}), status_code=201)

    @app.post("/api/tm/import", status_code=201)
    async def tm_import(
        file: UploadFile = File(...),
        format: Optional[str] = Form(None),
        source_locale: Optional[str] = Form(None),
        target_locale: Optional[str] = Form(None),
        client: Optional[str] = Form(None),
        domain: Optional[str] = Form(None),
        project_id: Optional[str] = Form(None),
        approved: Optional[str] = Form(None),
        db: Session = Depends(get_session),
    ):
        data = await _read_upload(file, MAX_UPLOAD_BYTES, "TM file")
        defaults: Dict[str, Any] = {}
        if source_locale:
            defaults["source_locale"] = source_locale
        if target_locale:
            defaults["target_locale"] = target_locale
        if client:
            defaults["client"] = client
        if domain:
            defaults["domain"] = domain
        pid = _form_int(project_id, "project_id")
        if pid is not None:
            defaults["project_id"] = pid
        if approved is not None and approved.strip() != "":
            defaults["approved"] = approved.strip()
        result = tm_service.import_units(
            db, file.filename or "import.tm", data, fmt=format, defaults=defaults
        )
        return JSONResponse(_json_safe(result), status_code=201)

    @app.get("/api/tm/export")
    def tm_export(
        format: str = "json",
        project_id: Optional[int] = None,
        client: Optional[str] = None,
        domain: Optional[str] = None,
        source_locale: Optional[str] = None,
        target_locale: Optional[str] = None,
        approved: Optional[bool] = None,
        db: Session = Depends(get_session),
    ):
        data, filename, media = tm_service.export_units(
            db,
            format,
            project_id=project_id,
            client=client,
            domain=domain,
            source_locale=source_locale,
            target_locale=target_locale,
            approved=approved,
        )
        return Response(
            content=data,
            media_type=media,
            headers={
                "Content-Disposition": 'attachment; filename="%s"' % filename,
                "Cache-Control": "no-store",
                "Content-Security-Policy": "default-src 'none'; sandbox",
            },
        )

    @app.post("/api/tm/lookup")
    def tm_lookup(body: TmLookupBody, db: Session = Depends(get_session)):
        return _json_safe(tm_service.lookup_units(db, body.model_dump()))

    @app.get("/api/tm/units/{unit_id}")
    def tm_units_get(unit_id: int, db: Session = Depends(get_session)):
        return _json_safe({"unit": tm_service.serialize_unit(tm_service.get_unit(db, unit_id))})

    @app.patch("/api/tm/units/{unit_id}")
    def tm_units_update(unit_id: int, body: TmUnitBody, db: Session = Depends(get_session)):
        unit = tm_service.get_unit(db, unit_id)
        unit = tm_service.update_unit(db, unit, body.model_dump(exclude_unset=True))
        return _json_safe({"unit": tm_service.serialize_unit(unit)})

    @app.delete("/api/tm/units/{unit_id}")
    def tm_units_delete(unit_id: int, db: Session = Depends(get_session)):
        unit = tm_service.get_unit(db, unit_id)
        tm_service.delete_unit(db, unit)
        return {"deleted": True, "id": unit_id}

    # ------------------------------------------------------------ term base

    @app.get("/api/terms")
    def terms_list(
        project_id: Optional[int] = None,
        client: Optional[str] = None,
        domain: Optional[str] = None,
        source_locale: Optional[str] = None,
        target_locale: Optional[str] = None,
        approved: Optional[bool] = None,
        forbidden: Optional[bool] = None,
        search: Optional[str] = None,
        page: int = 1,
        page_size: int = 50,
        db: Session = Depends(get_session),
    ):
        return _json_safe(
            term_service.list_entries(
                db,
                project_id=project_id,
                client=client,
                domain=domain,
                source_locale=source_locale,
                target_locale=target_locale,
                approved=approved,
                forbidden=forbidden,
                search=search,
                page=page,
                page_size=page_size,
            )
        )

    @app.post("/api/terms", status_code=201)
    def terms_create(body: TermBody, db: Session = Depends(get_session)):
        entry = term_service.create_entry(db, body.model_dump(exclude_unset=True))
        return JSONResponse(_json_safe({"entry": term_service.serialize_entry(entry)}), status_code=201)

    @app.post("/api/terms/import", status_code=201)
    async def terms_import(
        file: UploadFile = File(...),
        format: Optional[str] = Form(None),
        source_locale: Optional[str] = Form(None),
        target_locale: Optional[str] = Form(None),
        client: Optional[str] = Form(None),
        domain: Optional[str] = Form(None),
        project_id: Optional[str] = Form(None),
        approved: Optional[str] = Form(None),
        forbidden: Optional[str] = Form(None),
        case_sensitive: Optional[str] = Form(None),
        db: Session = Depends(get_session),
    ):
        data = await _read_upload(file, MAX_UPLOAD_BYTES, "Term file")
        defaults: Dict[str, Any] = {}
        if source_locale:
            defaults["source_locale"] = source_locale
        if target_locale:
            defaults["target_locale"] = target_locale
        if client:
            defaults["client"] = client
        if domain:
            defaults["domain"] = domain
        pid = _form_int(project_id, "project_id")
        if pid is not None:
            defaults["project_id"] = pid
        if approved is not None and approved.strip() != "":
            defaults["approved"] = approved.strip()
        if forbidden is not None and forbidden.strip() != "":
            defaults["forbidden"] = forbidden.strip()
        if case_sensitive is not None and case_sensitive.strip() != "":
            defaults["case_sensitive"] = case_sensitive.strip()
        result = term_service.import_entries(
            db, file.filename or "import.terms", data, fmt=format, defaults=defaults
        )
        return JSONResponse(_json_safe(result), status_code=201)

    @app.get("/api/terms/export")
    def terms_export(
        format: str = "csv",
        project_id: Optional[int] = None,
        client: Optional[str] = None,
        domain: Optional[str] = None,
        source_locale: Optional[str] = None,
        target_locale: Optional[str] = None,
        approved: Optional[bool] = None,
        forbidden: Optional[bool] = None,
        db: Session = Depends(get_session),
    ):
        data, filename, media = term_service.export_entries(
            db,
            format,
            project_id=project_id,
            client=client,
            domain=domain,
            source_locale=source_locale,
            target_locale=target_locale,
            approved=approved,
            forbidden=forbidden,
        )
        return Response(
            content=data,
            media_type=media,
            headers={
                "Content-Disposition": 'attachment; filename="%s"' % filename,
                "Cache-Control": "no-store",
                "Content-Security-Policy": "default-src 'none'; sandbox",
            },
        )

    @app.post("/api/terms/check")
    def terms_check(body: TermCheckBody, db: Session = Depends(get_session)):
        return _json_safe(term_service.check_terms(db, body.model_dump()))

    @app.get("/api/terms/{entry_id}")
    def terms_get(entry_id: int, db: Session = Depends(get_session)):
        return _json_safe({"entry": term_service.serialize_entry(term_service.get_entry(db, entry_id))})

    @app.patch("/api/terms/{entry_id}")
    def terms_update(entry_id: int, body: TermBody, db: Session = Depends(get_session)):
        entry = term_service.get_entry(db, entry_id)
        entry = term_service.update_entry(db, entry, body.model_dump(exclude_unset=True))
        return _json_safe({"entry": term_service.serialize_entry(entry)})

    @app.delete("/api/terms/{entry_id}")
    def terms_delete(entry_id: int, db: Session = Depends(get_session)):
        entry = term_service.get_entry(db, entry_id)
        term_service.delete_entry(db, entry)
        return {"deleted": True, "id": entry_id}

    # ------------------------------------------- style / reference documents

    @app.get("/api/style-documents")
    def style_list(
        kind: Optional[str] = None,
        project_id: Optional[int] = None,
        client: Optional[str] = None,
        domain: Optional[str] = None,
        db: Session = Depends(get_session),
    ):
        return _json_safe(
            {
                "items": style_service.list_documents(
                    db, kind=kind, project_id=project_id, client=client, domain=domain
                )
            }
        )

    @app.post("/api/style-documents", status_code=201)
    async def style_create(
        file: Optional[UploadFile] = File(None),
        content: Optional[str] = Form(None),
        title: Optional[str] = Form(None),
        kind: Optional[str] = Form(None),
        project_id: Optional[str] = Form(None),
        client: Optional[str] = Form(None),
        domain: Optional[str] = Form(None),
        source_locale: Optional[str] = Form(None),
        target_locale: Optional[str] = Form(None),
        db: Session = Depends(get_session),
    ):
        payload: Dict[str, Any] = {}
        if title is not None and title.strip() != "":
            payload["title"] = title
        if kind:
            payload["kind"] = kind
        if client is not None:
            payload["client"] = client
        if domain is not None:
            payload["domain"] = domain
        pid = _form_int(project_id, "project_id")
        if pid is not None:
            payload["project_id"] = pid
        if source_locale:
            payload["source_locale"] = source_locale
        if target_locale:
            payload["target_locale"] = target_locale
        data = b""
        filename = ""
        if file is not None and file.filename:
            data = await _read_upload(file, MAX_STYLE_DOC_BYTES + 3, "Style/reference document")
            filename = file.filename
        if data:
            doc = style_service.create_document_from_bytes(db, filename, data, payload)
        else:
            if content is None or not content.strip():
                raise ValidationError(
                    "Upload a UTF-8 text file or provide document content.", code="empty_file"
                )
            payload["content"] = content
            doc = style_service.create_document(db, payload)
        return JSONResponse(
            _json_safe({"document": style_service.serialize_document(doc, include_sections=True)}),
            status_code=201,
        )

    @app.get("/api/style-documents/{document_id}")
    def style_get(document_id: int, db: Session = Depends(get_session)):
        doc = style_service.get_document(db, document_id)
        return _json_safe(
            {"document": style_service.serialize_document(doc, include_sections=True)}
        )

    @app.delete("/api/style-documents/{document_id}")
    def style_delete(document_id: int, db: Session = Depends(get_session)):
        doc = style_service.get_document(db, document_id)
        style_service.delete_document(db, doc)
        return {"deleted": True, "id": document_id}

    # --------------------------------------------------- retrieval / index

    @app.get("/api/retrieval/settings")
    def retrieval_settings_get(db: Session = Depends(get_session)):
        return _json_safe(
            {
                "settings": settings_service.get_retrieval_settings(db),
                "index": rag_index.index_status(db),
            }
        )

    @app.put("/api/retrieval/settings")
    def retrieval_settings_update(
        body: Dict[str, Any] = Body(...), db: Session = Depends(get_session)
    ):
        result = settings_service.apply_retrieval_settings(db, body)
        return _json_safe(
            {
                "settings": result["settings"],
                "rebuilt": result["rebuilt"],
                "index": rag_index.index_status(db),
            }
        )

    @app.get("/api/retrieval/index")
    def retrieval_index_get(db: Session = Depends(get_session)):
        return _json_safe({"index": rag_index.index_status(db)})

    @app.post("/api/retrieval/index/rebuild")
    def retrieval_index_rebuild(db: Session = Depends(get_session)):
        return _json_safe({"index": retrieval_service.rebuild_index_now(db, reason="manual")})

    @app.get("/api/segments/{segment_id}/retrieval")
    def segment_retrieval_get(
        segment_id: int, refresh: bool = False, db: Session = Depends(get_session)
    ):
        segment = documents_service.get_segment(db, segment_id)
        document = documents_service.get_document(db, segment.document_id)
        project = projects_service.get_project(db, document.project_id)
        return _json_safe(
            retrieval_service.retrieve_segment(db, document, segment, project, refresh=refresh)
        )

    @app.post("/api/segments/{segment_id}/retrieval")
    def segment_retrieval_refresh(segment_id: int, db: Session = Depends(get_session)):
        segment = documents_service.get_segment(db, segment_id)
        document = documents_service.get_document(db, segment.document_id)
        project = projects_service.get_project(db, document.project_id)
        return _json_safe(
            retrieval_service.retrieve_segment(db, document, segment, project, refresh=True)
        )

    # --------------------------------------------------- local LLM / proposals

    @app.get("/api/ai/settings")
    def ai_settings_get(db: Session = Depends(get_session)):
        return _json_safe(
            {
                "settings": settings_service.public_llm_settings(db),
                "defaults": {
                    "base_url": DEFAULT_LLM_BASE_URL,
                    "model": DEFAULT_LLM_MODEL,
                    "model_path": DEFAULT_LLM_MODEL_PATH,
                    "timeout_seconds": DEFAULT_LLM_TIMEOUT_SECONDS,
                },
            }
        )

    @app.put("/api/ai/settings")
    def ai_settings_update(body: Dict[str, Any] = Body(...), db: Session = Depends(get_session)):
        return _json_safe({"settings": settings_service.update_llm_settings(db, body)})

    @app.get("/api/ai/status")
    def ai_status(request: Request, db: Session = Depends(get_session)):
        settings = settings_service.get_llm_settings(db)
        return _json_safe(
            llm_service.check_llm_status(settings, transport=request.app.state.llm_transport)
        )

    @app.post("/api/ai/chat")
    def ai_chat(
        request: Request,
        body: Optional[AiChatBody] = None,
        db: Session = Depends(get_session),
    ):
        if body is None:
            raise ValidationError("messages must be a non-empty list.")
        settings = settings_service.get_llm_settings(db)
        result = llm_service.chat_with_local_model(
            settings,
            body.messages,
            transport=request.app.state.llm_transport,
            max_tokens=body.max_tokens,
        )
        return _json_safe(
            {
                "message": {"role": "assistant", "content": result["text"]},
                "model": result["model"],
                "usage": result["usage"],
                "latency_ms": result["latency_ms"],
            }
        )

    @app.post("/api/segments/{segment_id}/proposals", status_code=201)
    def segment_proposals_create(
        segment_id: int,
        request: Request,
        body: Optional[ProposalGenerateBody] = None,
        db: Session = Depends(get_session),
    ):
        segment = documents_service.get_segment(db, segment_id)
        document = documents_service.get_document(db, segment.document_id)
        project = projects_service.get_project(db, document.project_id)
        refresh = True
        max_tokens = None
        draft_tokens = None
        if body is not None:
            if body.refresh_retrieval is not None:
                if not isinstance(body.refresh_retrieval, bool):
                    raise ValidationError("refresh_retrieval must be true or false.")
                refresh = body.refresh_retrieval
            max_tokens = body.max_tokens
            draft_tokens = body.draft_tokens
        proposal = agent_service.generate_proposal(
            db,
            document,
            segment,
            project,
            transport=request.app.state.llm_transport,
            refresh_retrieval=refresh,
            max_tokens=max_tokens,
            draft_tokens=draft_tokens,
        )
        return JSONResponse(
            _json_safe(
                {"proposal": agent_service.serialize_proposal(proposal, segment.current_version_no)}
            ),
            status_code=201,
        )

    @app.get("/api/segments/{segment_id}/proposals")
    def segment_proposals_list(segment_id: int, db: Session = Depends(get_session)):
        segment = documents_service.get_segment(db, segment_id)
        return _json_safe(
            {
                "items": agent_service.list_proposals(db, segment),
                "segment_id": segment.id,
                "current_version_no": segment.current_version_no,
            }
        )

    @app.get("/api/proposals/{proposal_id}")
    def proposal_get(proposal_id: int, db: Session = Depends(get_session)):
        proposal = agent_service.get_proposal(db, proposal_id)
        segment = documents_service.get_segment(db, proposal.segment_id)
        return _json_safe(
            {"proposal": agent_service.serialize_proposal(proposal, segment.current_version_no)}
        )

    @app.post("/api/proposals/{proposal_id}/accept")
    def proposal_accept(
        proposal_id: int,
        body: Optional[ProposalAcceptBody] = None,
        db: Session = Depends(get_session),
    ):
        proposal = agent_service.get_proposal(db, proposal_id)
        segment = documents_service.get_segment(db, proposal.segment_id)
        document = documents_service.get_document(db, proposal.document_id)
        project = projects_service.get_project(db, document.project_id)
        base_version = body.base_version if body is not None else None
        if base_version is not None and (
            isinstance(base_version, bool) or not isinstance(base_version, int)
        ):
            raise ValidationError("base_version must be an integer.", code="invalid_base_version")
        proposal, segment, changed = agent_service.accept_proposal(
            db, proposal, document, segment, project, base_version=base_version
        )
        detail = qa_service.get_segment_detail(db, document, segment, project)
        return _json_safe(
            {
                "proposal": agent_service.serialize_proposal(proposal, segment.current_version_no),
                "segment": detail,
                "changed": changed,
            }
        )

    @app.post("/api/proposals/{proposal_id}/reject")
    def proposal_reject(proposal_id: int, db: Session = Depends(get_session)):
        proposal = agent_service.get_proposal(db, proposal_id)
        segment = documents_service.get_segment(db, proposal.segment_id)
        document = documents_service.get_document(db, proposal.document_id)
        proposal = agent_service.reject_proposal(db, proposal, document)
        return _json_safe(
            {"proposal": agent_service.serialize_proposal(proposal, segment.current_version_no)}
        )

    # ------------------------------------------------------------- downloads

    @app.get("/api/exports/{export_id}/download")
    def exports_download(export_id: int, request: Request, db: Session = Depends(get_session)):
        record = report_service.get_export(db, export_id)
        path = export_service.export_path(request.app.state.paths, record)
        return FileResponse(
            str(path),
            media_type="application/xliff+xml",
            filename=record.filename,
            headers={
                "Cache-Control": "no-store",
                "Content-Security-Policy": "default-src 'none'; sandbox",
            },
        )

    @app.get("/api/reports/{report_id}/download")
    def reports_download(report_id: int, request: Request, db: Session = Depends(get_session)):
        record = report_service.get_report(db, report_id)
        path = report_service.report_path(request.app.state.paths, record)
        media_type = {
            "html": "text/html; charset=utf-8",
            "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            "csv": "text/csv; charset=utf-8",
        }.get(record.kind, "application/octet-stream")
        return FileResponse(
            str(path),
            media_type=media_type,
            filename=record.filename,
            headers={
                "Cache-Control": "no-store",
                "Content-Security-Policy": "default-src 'none'; sandbox",
            },
        )

    # --------------------------------------------------------- static frontend

    @app.get("/{full_path:path}", include_in_schema=False)
    async def frontend(full_path: str, request: Request):
        if full_path == "api" or full_path.startswith("api/"):
            return JSONResponse({"code": "not_found", "message": "API endpoint not found."}, status_code=404)
        dist = request.app.state.paths.frontend_dist
        if not dist.is_dir():
            if full_path in ("", "index.html"):
                return HTMLResponse(
                    "<!doctype html><html><head><meta charset='utf-8'><title>T.R.A.G.S</title></head>"
                    "<body style='font-family:Segoe UI,Arial,sans-serif;padding:32px'>"
                    "<h1>T.R.A.G.S — local backend</h1>"
                    "<p>The local API is running. The frontend has not been built yet: run "
                    "<code>npm run build</code> in <code>app/frontend</code>.</p>"
                    "<p>API health: <a href='/api/health'>/api/health</a></p></body></html>"
                )
            raise NotFoundError("File not found")
        dist_root = dist.resolve()
        index = (dist_root / "index.html").resolve()

        def index_response():
            response = FileResponse(index, media_type="text/html; charset=utf-8")
            response.headers["Content-Security-Policy"] = _FRONTEND_CSP
            response.headers["Cache-Control"] = "no-cache"
            return response

        if full_path:
            try:
                candidate = (dist_root / full_path).resolve()
                is_file = (
                    (candidate == dist_root or dist_root in candidate.parents)
                    and candidate.is_file()
                )
            except (OSError, ValueError):
                # Reserved device names (e.g. NUL on Windows), embedded NULs
                # and other unrepresentable paths are simply not static files.
                candidate = None
                is_file = False
            if is_file and candidate is not None:
                if candidate == index:
                    return index_response()
                return FileResponse(candidate)
        if not index.is_file():
            raise NotFoundError("Frontend entry point not found")
        return index_response()

    return app
