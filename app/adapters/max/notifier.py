"""Уведомления MAX по жизненному циклу задачи (ADR-0017)."""

from __future__ import annotations

import logging

from app.adapters.max.registry import MaxClientRegistry
from app.core.models import Channel, JobRecord, PipelineResult
from app.jobs.runner import PendingJob

logger = logging.getLogger(__name__)

MAX_TEXT_CHARS = 2000


class MaxNotifier:
    def __init__(self, clients: MaxClientRegistry) -> None:
        self.clients = clients

    async def ack(self, pending: PendingJob) -> None:
        job = pending.job
        if job.channel is not Channel.MAX or not job.chat_id:
            return
        text = "Принял голосовое, собираю КП…" if pending.audio_path else "Принял, собираю КП…"
        await self._send(job, text)

    async def completed(self, pending: PendingJob, result: PipelineResult) -> None:
        job = pending.job
        if job.channel is not Channel.MAX or not job.chat_id:
            return
        warnings = result.proposal.warnings
        text = result.artifact.summary_text or "Готово"
        if warnings:
            text += "\n\nПроверьте:\n" + "\n".join(f"— {warning}" for warning in warnings)
        filename = result.artifact.filename or f"{job.job_id}.pdf"
        try:
            client = self.clients.get(job.tenant_id)
            await client.send_document(
                job.chat_id,
                result.artifact.content_bytes or b"",
                filename,
                text[:MAX_TEXT_CHARS],
            )
        except Exception:  # noqa: BLE001 - сбой доставки не должен менять статус задачи
            logger.exception("не удалось отправить PDF в MAX", extra={"job_id": job.job_id})

    async def failed(self, pending: PendingJob, message: str) -> None:
        job = pending.job
        if job.channel is not Channel.MAX or not job.chat_id:
            return
        await self._send(job, f"Не получилось: {message}")

    async def interrupted(self, jobs: list[JobRecord]) -> None:
        for job in jobs:
            if job.channel is Channel.MAX and job.chat_id:
                await self._send(
                    job,
                    "Сервис перезапускался, задача прервана. Пришлите сообщение заново.",
                )

    async def _send(self, job: JobRecord, text: str) -> None:
        try:
            client = self.clients.get(job.tenant_id)
            await client.send_message(job.chat_id or "", text[:MAX_TEXT_CHARS])
        except Exception:  # noqa: BLE001 - уведомление не должно ломать обработку
            logger.warning(
                "не удалось отправить уведомление в MAX",
                extra={"job_id": job.job_id},
                exc_info=True,
            )
