"""Обработка событий MAX: аудио/текст → задача → PDF в чат (ADR-0017)."""

from __future__ import annotations

import logging
import uuid
from pathlib import Path
from urllib.parse import urlparse

from app.adapters.max.models import MaxUpdate
from app.adapters.max.registry import MaxClientRegistry
from app.config import Settings
from app.core.errors import MaxError, QueueFullError
from app.core.models import (
    Channel,
    DocumentType,
    IncomingRequest,
    JobRecord,
)
from app.core.tenants import TenantConfig, TenantRegistry
from app.jobs.runner import JobRunner, PendingJob
from app.storage.sqlite_repo import SqliteJobStore, utcnow

logger = logging.getLogger(__name__)

MAX_TEXT_CHARS = 4000
AUDIO_SUFFIXES = {".mp3", ".m4a", ".aac", ".ogg", ".oga", ".opus", ".webm", ".mp4", ".wav"}


class MaxService:
    def __init__(
        self,
        *,
        registry: TenantRegistry,
        store: SqliteJobStore,
        runner: JobRunner,
        clients: MaxClientRegistry,
        settings: Settings,
    ) -> None:
        self.registry = registry
        self.store = store
        self.runner = runner
        self.clients = clients
        self.settings = settings

    async def handle_update(self, tenant: TenantConfig, update: MaxUpdate) -> None:
        if update.update_type == "bot_started":
            await self._handle_started(tenant, update)
            return
        if update.update_type != "message_created":
            return

        message = update.message
        if message is None or message.body is None:
            return
        sender = message.sender
        recipient = message.recipient
        if sender is not None and sender.is_bot:
            return
        chat_id = recipient.chat_id if recipient else None
        user_id = sender.user_id if sender else None
        if chat_id is None:
            return
        if not self._allowed(tenant, chat_id, user_id):
            logger.info(
                "MAX: чат/пользователь не в allow-list",
                extra={"tenant_id": tenant.tenant_id, "chat_id": chat_id, "user_id": user_id},
            )
            return

        client = self.clients.get(tenant.tenant_id)
        text = (message.body.text or "").strip()
        if text.startswith("/"):
            await self._send(client, str(chat_id), self._instructions())
            return
        if len(text) > MAX_TEXT_CHARS:
            await self._send(client, str(chat_id), f"Текст длиннее {MAX_TEXT_CHARS} символов.")
            return

        audio_url = next(
            (
                attachment.payload.get("url")
                for attachment in message.body.attachments
                if attachment.type == "audio" and attachment.payload.get("url")
            ),
            None,
        )
        if not text and not audio_url:
            await self._send(client, str(chat_id), self._instructions())
            return

        job_id = uuid.uuid4().hex
        audio_path: Path | None = None
        if audio_url:
            suffix = Path(urlparse(audio_url).path).suffix.lower()
            if suffix not in AUDIO_SUFFIXES:
                suffix = ".bin"
            self.settings.tmp_dir.mkdir(parents=True, exist_ok=True)
            audio_path = self.settings.tmp_dir / f"{job_id}{suffix}"
            try:
                await client.download_audio(
                    audio_url, audio_path, self.settings.max_audio_max_bytes
                )
            except MaxError as exc:
                logger.warning("MAX: не удалось скачать аудио", extra={"error": str(exc)})
                await self._send(client, str(chat_id), "Не удалось скачать голосовое. Пришлите ещё раз.")
                return

        mid = message.body.mid or f"{chat_id}:{update.timestamp}"
        now = utcnow()
        job = JobRecord(
            job_id=job_id,
            tenant_id=tenant.tenant_id,
            idempotency_key=f"max:{mid}",
            channel=Channel.MAX,
            chat_id=str(chat_id),
            doc_type=DocumentType.PROPOSAL,
            created_at=now,
            updated_at=now,
        )
        try:
            stored, created = await self.store.create_or_get(job)
        except Exception:
            if audio_path:
                audio_path.unlink(missing_ok=True)
            raise
        if not created:
            if audio_path:
                audio_path.unlink(missing_ok=True)
            return

        if not self.runner.can_accept():
            await self.store.delete(job_id)
            if audio_path:
                audio_path.unlink(missing_ok=True)
            raise QueueFullError()

        incoming = IncomingRequest(
            request_id=job_id,
            tenant_id=tenant.tenant_id,
            channel=Channel.MAX,
            user_id=str(user_id or chat_id),
            chat_id=str(chat_id),
            doc_type=DocumentType.PROPOSAL,
            text_input=text or None,
        )
        try:
            self.runner.submit(
                PendingJob(job=stored, request=incoming, audio_path=audio_path)
            )
        except QueueFullError:
            await self.store.delete(job_id)
            if audio_path:
                audio_path.unlink(missing_ok=True)
            raise

    async def _handle_started(self, tenant: TenantConfig, update: MaxUpdate) -> None:
        chat_id = update.chat_id or (update.message.recipient.chat_id if update.message and update.message.recipient else None)
        user_id = update.user.user_id if update.user else None
        if chat_id is None or not self._allowed(tenant, chat_id, user_id):
            return
        client = self.clients.get(tenant.tenant_id)
        await self._send(client, str(chat_id), self._instructions())

    def _allowed(self, tenant: TenantConfig, chat_id: int, user_id: int | None) -> bool:
        chats = tenant.channels.max.allowed_chat_ids
        if chats and str(chat_id) not in chats:
            return False
        users = tenant.channels.max.allowed_user_ids
        if users and str(user_id) not in users:
            return False
        return True

    @staticmethod
    def _instructions() -> str:
        return (
            "Пришлите голосовое сообщение или текст с составом КП — "
            "я соберу коммерческое предложение в PDF."
        )

    @staticmethod
    async def _send(client, chat_id: str, text: str) -> None:
        try:
            await client.send_message(chat_id, text)
        except Exception:  # noqa: BLE001 - ответ в чат не должен ломать webhook
            logger.warning("MAX: не удалось отправить сообщение", exc_info=True)
