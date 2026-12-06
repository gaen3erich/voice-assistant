"""Тонкий клиент MAX Bot API: сообщения, загрузка PDF, скачивание аудио (ADR-0017)."""

from __future__ import annotations

import asyncio
import logging
import ssl
from pathlib import Path
from urllib.parse import urlparse

import certifi
import httpx

from app.core.errors import MaxApiError, MaxAuthError, TenantConfigError

logger = logging.getLogger(__name__)

AUTH_HOST_SUFFIXES = (".max.ru", ".oneme.ru", ".okcdn.ru")
ATTACHMENT_NOT_READY = "attachment.not.ready"


class MaxApiClient:
    def __init__(
        self,
        token: str,
        *,
        base_url: str = "https://platform-api2.max.ru",
        timeout_sec: int = 20,
        upload_timeout_sec: int = 30,
        ca_bundle: Path | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
        retry_delay: float = 0.5,
    ) -> None:
        if not token.strip():
            raise MaxAuthError("MAX token пуст")
        self.token = token.strip()
        self.base_url = base_url.rstrip("/")
        self.retry_delay = retry_delay
        self._verify = _ssl_context(ca_bundle)
        self._transport = transport
        self._client = httpx.AsyncClient(
            base_url=self.base_url,
            timeout=httpx.Timeout(timeout_sec),
            verify=self._verify,
            headers={"Authorization": self.token},
            transport=transport,
            follow_redirects=True,
        )
        self._external = httpx.AsyncClient(
            timeout=httpx.Timeout(timeout_sec),
            verify=self._verify,
            transport=transport,
            follow_redirects=True,
        )
        self._upload_timeout = httpx.Timeout(upload_timeout_sec)
        self._audio_timeout = httpx.Timeout(timeout_sec)

    async def aclose(self) -> None:
        await self._client.aclose()
        await self._external.aclose()

    async def send_message(
        self,
        chat_id: str,
        text: str,
        attachments: list[dict] | None = None,
    ) -> None:
        payload: dict = {"text": text}
        if attachments:
            payload["attachments"] = attachments
        response = await self._client.post(
            "/messages", params={"chat_id": chat_id}, json=payload
        )
        self._check(response)

    async def subscribe(
        self,
        url: str,
        secret: str,
        *,
        update_types: list[str] | None = None,
    ) -> None:
        response = await self._client.post(
            "/subscriptions",
            json={
                "url": url,
                "secret": secret,
                "update_types": update_types or ["message_created", "bot_started"],
            },
        )
        self._check(response)

    async def upload_file(self, content: bytes, filename: str, mime: str) -> str:
        response = await self._client.post("/uploads", params={"type": "file"})
        self._check(response)
        upload = response.json()
        upload_url = upload.get("url")
        if not upload_url:
            raise MaxApiError("MAX не вернул URL загрузки файла")

        headers = {}
        allowed = _host_allowed(upload_url)
        if allowed:
            headers["Authorization"] = self.token
        uploaded = await (self._client if allowed else self._external).post(
            upload_url,
            files={"data": (filename, content, mime)},
            headers=headers,
            timeout=self._upload_timeout,
        )
        self._check(uploaded)
        payload = uploaded.json() if uploaded.content else {}
        token = payload.get("token") or upload.get("token")
        if not token:
            raise MaxApiError("MAX не вернул токен загруженного файла")
        return str(token)

    async def send_document(
        self,
        chat_id: str,
        content: bytes,
        filename: str,
        text: str,
        *,
        mime: str = "application/pdf",
    ) -> None:
        token = await self.upload_file(content, filename, mime)
        attachments = [{"type": "file", "payload": {"token": token}}]
        for attempt in range(5):
            try:
                await self.send_message(chat_id, text, attachments=attachments)
                return
            except MaxApiError as exc:
                if exc.api_code != ATTACHMENT_NOT_READY or attempt == 4:
                    raise
                await asyncio.sleep(self.retry_delay * (2**attempt))

    async def download_audio(self, url: str, destination: Path, max_bytes: int) -> Path:
        parsed = urlparse(url)
        if parsed.scheme != "https" or not parsed.hostname:
            raise MaxApiError("MAX вернул некорректный URL аудио")
        headers = {}
        allowed = _host_allowed(url)
        if allowed:
            headers["Authorization"] = self.token
        response = await (self._client if allowed else self._external).get(
            url, headers=headers, timeout=self._audio_timeout
        )
        if response.status_code >= 400:
            raise MaxApiError(f"MAX не отдал аудио: HTTP {response.status_code}")
        if len(response.content) > max_bytes:
            raise MaxApiError("Аудио из MAX больше допустимого размера")
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_bytes(response.content)
        return destination

    def _check(self, response: httpx.Response) -> None:
        payload: dict = {}
        if response.content:
            try:
                payload = response.json()
            except ValueError:
                payload = {}
        if response.status_code >= 400 or payload.get("success") is False:
            code = str(payload.get("code") or "") or None
            message = str(payload.get("message") or f"HTTP {response.status_code}")
            raise MaxApiError(f"MAX API: {message}", api_code=code)


def _host_allowed(url: str) -> bool:
    host = (urlparse(url).hostname or "").lower()
    return host == "max.ru" or any(host.endswith(suffix) for suffix in AUTH_HOST_SUFFIXES)


def _ssl_context(ca_bundle: Path | None) -> ssl.SSLContext | bool:
    if ca_bundle is None:
        return True
    path = Path(ca_bundle)
    if not path.is_file():
        raise TenantConfigError(f"Не найден CA-bundle MAX: {path}")
    context = ssl.create_default_context(cafile=certifi.where())
    context.load_verify_locations(cafile=str(path))
    return context
