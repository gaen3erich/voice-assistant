"""Фоновое исполнение задач в процессе сервиса (ADR-0009).

Один `JobRunner` на приложение, Uvicorn запускается с `--workers 1`.
"""

from __future__ import annotations

import asyncio
import logging
import shutil
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path

from app.config import Settings
from app.core.errors import AppError, QueueFullError
from app.core.models import IncomingRequest, JobRecord
from app.core.pipeline import Pipeline
from app.core.tenants import TenantRegistry
from app.storage.sqlite_repo import SqliteJobStore, utcnow

logger = logging.getLogger(__name__)


@dataclass
class PendingJob:
    job: JobRecord
    request: IncomingRequest
    audio_path: Path | None


class JobRunner:
    def __init__(
        self,
        *,
        pipeline: Pipeline,
        store: SqliteJobStore,
        registry: TenantRegistry,
        settings: Settings,
        notifier=None,
    ) -> None:
        self.pipeline = pipeline
        self.store = store
        self.registry = registry
        self.settings = settings
        self.notifier = notifier
        self._semaphore = asyncio.Semaphore(settings.max_concurrent_jobs)
        self._tasks: set[asyncio.Task[None]] = set()
        self._pending: dict[str, PendingJob] = {}

    @property
    def active_jobs(self) -> int:
        return len(self._pending)

    def can_accept(self) -> bool:
        return len(self._pending) < self.settings.max_queue_size

    async def start(self) -> None:
        failed = await self.store.fail_interrupted()
        if failed:
            logger.warning("прерванные задачи помечены ошибкой", extra={"count": len(failed)})
            await self._safe_notify("interrupted", failed)
        shutil.rmtree(self.settings.tmp_dir, ignore_errors=True)
        self.settings.tmp_dir.mkdir(parents=True, exist_ok=True)

    async def stop(self) -> None:
        tasks = list(self._tasks)
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)

    def submit(self, pending: PendingJob) -> None:
        if not self.can_accept():
            raise QueueFullError()
        self._pending[pending.job.job_id] = pending
        task = asyncio.create_task(self._run(pending))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def _run(self, pending: PendingJob) -> None:
        job_id = pending.job.job_id
        await self._safe_notify("ack", pending)
        async with self._semaphore:
            try:
                tenant = self.registry.load(pending.job.tenant_id)
                result = await self.pipeline.run(
                    tenant=tenant,
                    request=pending.request,
                    job_id=job_id,
                    audio_path=pending.audio_path,
                    on_stage=lambda stage: self.store.set_stage(job_id, stage),
                )
                expires_at = utcnow() + timedelta(hours=self.settings.artifact_ttl_hours)
                artifact_dir = self.settings.artifacts_dir / pending.job.tenant_id
                artifact_dir.mkdir(parents=True, exist_ok=True)
                filename = result.artifact.filename or f"{job_id}.pdf"
                target = artifact_dir / f"{job_id}.pdf"
                temporary = target.with_suffix(target.suffix + ".tmp")
                temporary.write_bytes(result.artifact.content_bytes or b"")
                temporary.replace(target)

                await self.store.complete(
                    job_id,
                    transcript=result.transcript,
                    summary_text=result.artifact.summary_text,
                    warnings=result.proposal.warnings,
                    artifact_filename=filename,
                    artifact_path=str(target),
                    expires_at=expires_at,
                )
                await self._safe_notify("completed", pending, result)
                logger.info(
                    "задача завершена",
                    extra={
                        "job_id": job_id,
                        "tenant_id": pending.job.tenant_id,
                        "items": len(result.proposal.items),
                    },
                )
            except AppError as exc:
                logger.warning(
                    "задача завершилась ошибкой",
                    extra={"job_id": job_id, "error_code": exc.code, "error": str(exc)},
                )
                await self.store.fail(job_id, error=exc.user_message, error_code=exc.code)
                await self._safe_notify("failed", pending, exc.user_message)
            except asyncio.CancelledError:
                await self.store.fail(
                    job_id, error="Сервис остановлен", error_code="cancelled"
                )
                raise
            except Exception as exc:  # noqa: BLE001 - любая неожиданная ошибка не должна терять задачу
                logger.exception("неожиданная ошибка задачи", extra={"job_id": job_id})
                await self.store.fail(
                    job_id,
                    error="Внутренняя ошибка сервиса. Попробуйте ещё раз.",
                    error_code="internal_error",
                )
                await self._safe_notify(
                    "failed", pending, "Внутренняя ошибка сервиса. Попробуйте ещё раз."
                )
            finally:
                self._pending.pop(job_id, None)
                if pending.audio_path:
                    pending.audio_path.unlink(missing_ok=True)

    async def _safe_notify(self, method_name: str, *args) -> None:
        if self.notifier is None:
            return
        method = getattr(self.notifier, method_name, None)
        if method is None:
            return
        try:
            await method(*args)
        except Exception:  # noqa: BLE001 - сбой уведомления не должен ломать задачу
            logger.exception("ошибка уведомления", extra={"notify": method_name})
