"""Точка входа FastAPI и сборка зависимостей.

Запуск: `uvicorn app.main:create_app --factory --workers 1` (ADR-0009).
"""

from __future__ import annotations

import asyncio
import logging
import time
import uuid
from contextlib import asynccontextmanager, suppress

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles

from app.adapters.catalog.registry import TenantCatalogProvider
from app.adapters.channels.max import router as max_router
from app.adapters.channels.pwa import router as pwa_router
from app.adapters.llm.openai_compat import OpenAICompatibleExtractor
from app.adapters.max.notifier import MaxNotifier
from app.adapters.max.registry import MaxClientRegistry
from app.adapters.max.service import MaxService
from app.adapters.renderer.pdf_weasy import WeasyPdfRenderer
from app.adapters.stt.nexara import NexaraSTTProvider
from app.config import PROJECT_ROOT, Settings, get_settings
from app.context import AppContext
from app.core.audio import AudioNormalizer, resolve_ffmpeg_binary
from app.core.errors import AppError
from app.core.pipeline import Pipeline
from app.core.tenants import TenantRegistry
from app.jobs.catalog_sync import catalog_sync_loop
from app.jobs.maintenance import cleanup_loop
from app.jobs.runner import JobRunner
from app.logging_setup import configure_logging, correlation_id
from app.storage.sqlite_repo import SqliteJobStore

APP_VERSION = "0.1.0"
logger = logging.getLogger(__name__)

STATUS_BY_CODE = {
    "auth_error": 401,
    "rate_limited": 429,
    "queue_full": 429,
    "tenant_not_found": 404,
    "job_not_found": 404,
    "artifact_gone": 410,
    "artifact_not_ready": 409,
    "validation_error": 400,
    "audio_too_large": 413,
    "audio_too_long": 413,
    "empty_transcript": 422,
    "stt_bad_request": 422,
    "audio_error": 422,
    "audio_conversion_failed": 422,
    "stt_quota": 402,
    "stt_unavailable": 503,
    "llm_unavailable": 503,
    "extraction_error": 422,
    "stt_error": 502,
    "render_error": 500,
    "tenant_config_error": 500,
    "stt_auth": 500,
    "internal_error": 500,
}


def build_stt(settings: Settings) -> NexaraSTTProvider:
    api_key = settings.nexara_api_key
    if api_key is None or not api_key.get_secret_value():
        raise RuntimeError("NEXARA_API_KEY не задан: скопируйте .env.example в .env и заполните")
    return NexaraSTTProvider(
        api_key=api_key.get_secret_value(),
        api_url=settings.nexara_api_url,
        model=settings.nexara_model,
        language=settings.nexara_language,
        timeout_sec=settings.stt_timeout_sec,
        retries=settings.stt_retries,
    )


def build_llm(settings: Settings) -> OpenAICompatibleExtractor:
    api_key = settings.llm_api_key
    if api_key is None or not api_key.get_secret_value():
        raise RuntimeError("LLM_API_KEY не задан: скопируйте .env.example в .env и заполните")
    return OpenAICompatibleExtractor(
        api_key=api_key.get_secret_value(),
        base_url=settings.llm_base_url,
        model=settings.llm_model,
        timeout_sec=settings.llm_timeout_sec,
        retries=settings.llm_retries,
    )


def create_app(
    settings: Settings | None = None,
    *,
    stt=None,
    llm=None,
    renderer=None,
    max_clients=None,
) -> FastAPI:
    settings = settings or get_settings()
    configure_logging(settings.log_level)
    settings.ensure_dirs()

    registry = TenantRegistry(settings.tenants_dir)
    store = SqliteJobStore(settings.state_db_path)
    stt_provider = stt or build_stt(settings)
    llm_provider = llm or build_llm(settings)
    renderer = renderer or WeasyPdfRenderer(settings.render_timeout_sec)
    catalog = TenantCatalogProvider(
        registry,
        cache_dir=settings.catalog_cache_dir,
        refresh_sec=settings.catalog_refresh_sec,
    )

    pipeline = Pipeline(
        stt=stt_provider,
        llm=llm_provider,
        renderer=renderer,
        catalog=catalog,
        audio_normalizer=AudioNormalizer(
            ffmpeg_bin=resolve_ffmpeg_binary(settings.ffmpeg_bin),
            max_bytes=settings.max_audio_mb * 1024 * 1024,
            max_duration_sec=settings.max_audio_duration_sec,
            timeout_sec=settings.ffmpeg_timeout_sec,
            tmp_root=settings.tmp_dir,
        ),
        silence_peak=settings.audio_silence_peak,
    )
    max_clients = max_clients or MaxClientRegistry(registry, settings)
    runner = JobRunner(
        pipeline=pipeline,
        store=store,
        registry=registry,
        settings=settings,
        notifier=MaxNotifier(max_clients),
    )
    max_service = MaxService(
        registry=registry,
        store=store,
        runner=runner,
        clients=max_clients,
        settings=settings,
    )

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        from app.adapters.channels.auth import LoginRateLimiter, SessionSigner

        await store.init()
        await runner.start()
        janitor = asyncio.create_task(cleanup_loop(store, settings))
        catalog_sync = asyncio.create_task(
            catalog_sync_loop(catalog, settings.catalog_refresh_sec)
        )
        try:
            yield
        finally:
            for task in (janitor, catalog_sync):
                task.cancel()
                with suppress(asyncio.CancelledError):
                    await task
            await runner.stop()
            await catalog.aclose()
            await max_clients.aclose()
            for provider in (stt_provider, llm_provider):
                close = getattr(provider, "aclose", None)
                if close is not None:
                    await close()

    app = FastAPI(title="Voice-to-Doc", version=APP_VERSION, lifespan=lifespan)

    from app.adapters.channels.auth import LoginRateLimiter, SessionSigner

    app.state.ctx = AppContext(
        settings=settings,
        registry=registry,
        store=store,
        runner=runner,
        signer=SessionSigner(settings.require_secret("session_secret"), settings.cookie_max_age_sec),
        limiter=LoginRateLimiter(settings.login_rate_limit_per_min),
        max=max_service,
    )

    @app.exception_handler(AppError)
    async def handle_app_error(_: Request, exc: AppError):
        status = STATUS_BY_CODE.get(exc.code, 500)
        if status >= 500:
            logger.error("ошибка запроса", extra={"error_code": exc.code}, exc_info=exc)
        return JSONResponse(
            status_code=status,
            content={"error": {"code": exc.code, "message": exc.user_message}},
        )

    @app.exception_handler(RequestValidationError)
    async def handle_validation_error(_: Request, exc: RequestValidationError):
        first = exc.errors()[0] if exc.errors() else {}
        location = ".".join(str(part) for part in first.get("loc", ()))
        return JSONResponse(
            status_code=400,
            content={
                "error": {
                    "code": "validation_error",
                    "message": f"Запрос заполнен неверно: {location}",
                }
            },
        )

    @app.middleware("http")
    async def correlation_middleware(request: Request, call_next):
        current = request.headers.get("X-Request-ID") or uuid.uuid4().hex[:12]
        token = correlation_id.set(current)
        started = time.perf_counter()
        try:
            response = await call_next(request)
        except Exception:
            logger.exception("необработанная ошибка", extra={"path": request.url.path})
            raise
        response.headers["X-Request-ID"] = current
        logger.info(
            "request",
            extra={
                "method": request.method,
                "path": request.url.path,
                "status_code": response.status_code,
                "duration_ms": round((time.perf_counter() - started) * 1000, 1),
            },
        )
        correlation_id.reset(token)
        return response

    @app.get("/health")
    async def health() -> dict:
        ffmpeg_status = "ok"
        detail = None
        try:
            resolve_ffmpeg_binary(settings.ffmpeg_bin)
        except Exception as exc:  # noqa: BLE001 - health должен отвечать, а не падать
            ffmpeg_status = "missing"
            detail = str(exc)

        db_status = "ok"
        try:
            await store.get("health-probe")
        except Exception:  # noqa: BLE001
            db_status = "error"

        status = "ok" if ffmpeg_status == "ok" and db_status == "ok" else "degraded"
        return {
            "status": status,
            "version": APP_VERSION,
            "ffmpeg": ffmpeg_status,
            "db": db_status,
            "tenants": registry.tenant_ids(),
            "detail": detail,
        }

    @app.get("/", include_in_schema=False)
    async def root():
        tenant_ids = registry.tenant_ids()
        if len(tenant_ids) == 1:
            return RedirectResponse(f"/pwa/{tenant_ids[0]}", status_code=307)
        return JSONResponse({"tenants": tenant_ids})

    static_dir = PROJECT_ROOT / "app" / "static"
    if static_dir.is_dir():
        app.mount("/static", StaticFiles(directory=static_dir), name="static")

    app.include_router(pwa_router)
    app.include_router(max_router)
    return app
