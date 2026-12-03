"""HTTP-канал Web PWA: вход по ссылке/коду, приём голоса, статус задачи, артефакт."""

from __future__ import annotations

import re
import uuid
from pathlib import Path
from urllib.parse import urlparse

from fastapi import APIRouter, Depends, File, Form, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse
from pydantic import BaseModel

from app.adapters.channels.auth import (
    check_tenant_token,
    cookie_name,
)
from app.context import AppContext
from app.core.errors import (
    ArtifactGoneError,
    ArtifactNotReadyError,
    AudioTooLargeError,
    AuthError,
    JobNotFoundError,
    QueueFullError,
    TenantConfigError,
    ValidationError,
)
from app.core.models import (
    Channel,
    DocumentType,
    IncomingRequest,
    JobRecord,
    JobStatus,
)
from app.core.tenants import TenantConfig
from app.jobs.runner import PendingJob
from app.storage.sqlite_repo import utcnow

router = APIRouter()

INDEX_PATH = Path(__file__).resolve().parents[2] / "static" / "pwa" / "index.html"
ALLOWED_AUDIO_SUFFIXES = {".ogg", ".oga", ".m4a", ".mp3", ".webm", ".mp4", ".wav", ".aac", ".flac"}
IDEMPOTENCY_RE = re.compile(r"^[A-Za-z0-9._-]{1,100}$")
MAX_TEXT_CHARS = 4000


class SessionRequest(BaseModel):
    token: str


def get_ctx(request: Request) -> AppContext:
    return request.app.state.ctx


def _client_ip(request: Request) -> str:
    return request.client.host if request.client else "unknown"


def _is_authenticated(ctx: AppContext, tenant: TenantConfig, request: Request) -> bool:
    value = request.cookies.get(cookie_name(tenant.tenant_id))
    if not value:
        return False
    try:
        return ctx.signer.verify(tenant, value)
    except TenantConfigError:
        return False


async def require_session(tenant_id: str, request: Request) -> TenantConfig:
    ctx = get_ctx(request)
    tenant = ctx.registry.load(tenant_id)
    value = request.cookies.get(cookie_name(tenant_id))
    if not value or not ctx.signer.verify(tenant, value):
        raise AuthError()
    return tenant


def _check_origin(request: Request) -> None:
    origin = request.headers.get("Origin")
    if not origin:
        return
    if urlparse(origin).netloc != request.url.netloc:
        raise AuthError("Запрос пришёл с чужого origin")


def _check_csrf(request: Request, *, require_custom_header: bool) -> None:
    if require_custom_header:
        marker = request.headers.get("X-Requested-With") or request.headers.get("Idempotency-Key")
        if not marker:
            raise AuthError("Нет CSRF-заголовка")
    _check_origin(request)


def _set_session_cookie(ctx: AppContext, response, tenant: TenantConfig) -> None:
    response.set_cookie(
        key=cookie_name(tenant.tenant_id),
        value=ctx.signer.issue(tenant),
        max_age=ctx.settings.cookie_max_age_sec,
        httponly=True,
        samesite="lax",
        secure=ctx.settings.cookie_secure,
        path="/",
    )
    response.headers["Cache-Control"] = "no-store"
    response.headers["Referrer-Policy"] = "no-referrer"


@router.get("/pwa/{tenant_id}", include_in_schema=False)
async def pwa_entry(tenant_id: str, request: Request, token: str | None = None):
    ctx = get_ctx(request)
    tenant = ctx.registry.load(tenant_id)

    if token:
        ctx.limiter.check(_client_ip(request))
        check_tenant_token(tenant, token)
        response = RedirectResponse(url=f"/pwa/{tenant_id}", status_code=303)
        _set_session_cookie(ctx, response, tenant)
        return response

    if not INDEX_PATH.is_file():
        raise ValidationError("Фронтенд PWA не собран")
    return FileResponse(
        INDEX_PATH,
        media_type="text/html",
        headers={"Cache-Control": "no-store"},
    )


@router.get("/api/v1/pwa/{tenant_id}/session")
async def session_status(tenant_id: str, request: Request) -> dict:
    ctx = get_ctx(request)
    tenant = ctx.registry.load(tenant_id)
    return {
        "authenticated": _is_authenticated(ctx, tenant, request),
        "tenant_id": tenant.tenant_id,
        "company_name": tenant.company_name,
    }


@router.post("/api/v1/pwa/{tenant_id}/session")
async def login(tenant_id: str, payload: SessionRequest, request: Request):
    ctx = get_ctx(request)
    tenant = ctx.registry.load(tenant_id)
    ctx.limiter.check(_client_ip(request))
    _check_origin(request)
    check_tenant_token(tenant, payload.token)

    response = JSONResponse({"authenticated": True, "company_name": tenant.company_name})
    _set_session_cookie(ctx, response, tenant)
    return response


@router.post("/api/v1/pwa/{tenant_id}/jobs", status_code=202)
async def create_job(
    tenant_id: str,
    request: Request,
    tenant: TenantConfig = Depends(require_session),
    audio: UploadFile | None = File(default=None),
    text_input: str | None = Form(default=None),
    doc_type: str = Form(default="proposal"),
):
    ctx = get_ctx(request)
    _check_csrf(request, require_custom_header=True)

    if doc_type != DocumentType.PROPOSAL.value:
        raise ValidationError("Сейчас поддержано только коммерческое предложение")
    if not ctx.runner.can_accept():
        raise QueueFullError()

    text = (text_input or "").strip()
    if text and len(text) > MAX_TEXT_CHARS:
        raise ValidationError(f"Текст длиннее {MAX_TEXT_CHARS} символов")
    if not text and audio is None:
        raise ValidationError("Нужен голос или текст")

    job_id = uuid.uuid4().hex
    upload_path: Path | None = None
    if audio is not None:
        content = await audio.read()
        limit = ctx.settings.max_audio_mb * 1024 * 1024
        if len(content) > limit:
            raise AudioTooLargeError(f"Файл больше {ctx.settings.max_audio_mb} МБ")
        if not content:
            raise ValidationError("Пришёл пустой аудиофайл")
        suffix = Path(audio.filename or "").suffix.lower()
        if suffix not in ALLOWED_AUDIO_SUFFIXES:
            suffix = ".bin"
        ctx.settings.tmp_dir.mkdir(parents=True, exist_ok=True)
        upload_path = ctx.settings.tmp_dir / f"{job_id}-upload{suffix}"
        upload_path.write_bytes(content)

    idempotency_key = request.headers.get("Idempotency-Key")
    if idempotency_key and not IDEMPOTENCY_RE.match(idempotency_key):
        if upload_path:
            upload_path.unlink(missing_ok=True)
        raise ValidationError("Некорректный Idempotency-Key")

    now = utcnow()
    job = JobRecord(
        job_id=job_id,
        tenant_id=tenant_id,
        idempotency_key=idempotency_key,
        doc_type=DocumentType.PROPOSAL,
        created_at=now,
        updated_at=now,
    )
    try:
        stored, created = await ctx.store.create_or_get(job)
    except Exception:
        if upload_path:
            upload_path.unlink(missing_ok=True)
        raise

    if not created:
        if upload_path:
            upload_path.unlink(missing_ok=True)
        return JSONResponse(status_code=200, content=_job_payload(stored))

    incoming = IncomingRequest(
        request_id=job_id,
        tenant_id=tenant_id,
        channel=Channel.PWA,
        user_id=tenant_id,
        chat_id=tenant_id,
        doc_type=DocumentType.PROPOSAL,
        text_input=text or None,
    )
    ctx.runner.submit(PendingJob(job=stored, request=incoming, audio_path=upload_path))
    return JSONResponse(status_code=202, content=_job_payload(stored))


@router.get("/api/v1/pwa/{tenant_id}/jobs/{job_id}")
async def job_status(
    tenant_id: str,
    job_id: str,
    request: Request,
    tenant: TenantConfig = Depends(require_session),
) -> dict:
    ctx = get_ctx(request)
    job = await _load_job(ctx, tenant_id, job_id)
    return _job_payload(job)


@router.get("/api/v1/pwa/{tenant_id}/jobs/{job_id}/artifact")
async def job_artifact(
    tenant_id: str,
    job_id: str,
    request: Request,
    tenant: TenantConfig = Depends(require_session),
):
    ctx = get_ctx(request)
    job = await _load_job(ctx, tenant_id, job_id)

    if job.status is JobStatus.EXPIRED:
        raise ArtifactGoneError()
    if job.status is not JobStatus.COMPLETED or not job.artifact_path:
        raise ArtifactNotReadyError()

    path = Path(job.artifact_path).resolve()
    artifacts_root = ctx.settings.artifacts_dir.resolve()
    if not path.is_relative_to(artifacts_root) or not path.is_file():
        raise ArtifactGoneError("Файл документа не найден")

    return FileResponse(
        path,
        media_type="application/pdf",
        filename=job.artifact_filename or f"{job_id}.pdf",
        headers={"Cache-Control": "private, no-store"},
    )


async def _load_job(ctx: AppContext, tenant_id: str, job_id: str) -> JobRecord:
    job = await ctx.store.get(job_id)
    if job is None or job.tenant_id != tenant_id:
        raise JobNotFoundError()
    return job


def _job_payload(job: JobRecord) -> dict:
    payload = {
        "job_id": job.job_id,
        "status": job.status.value,
        "stage": job.stage.value,
        "warnings": job.warnings,
        "summary": job.summary_text,
        "error": job.error,
        "error_code": job.error_code,
        "created_at": job.created_at.isoformat(),
        "expires_at": job.expires_at.isoformat() if job.expires_at else None,
    }
    if job.transcript:
        payload["transcript"] = job.transcript
    if job.status is JobStatus.COMPLETED:
        payload["artifact_url"] = f"/api/v1/pwa/{job.tenant_id}/jobs/{job.job_id}/artifact"
        payload["filename"] = job.artifact_filename
    return payload
