"""Прайс из Google Sheets по публичной CSV-ссылке (ADR-0018)."""

from __future__ import annotations

import asyncio
import hashlib
import logging
import os
import time
from pathlib import Path
from urllib.parse import urlparse

import httpx

from app.adapters.catalog.csv_loader import parse_catalog_csv
from app.core.errors import TenantConfigError
from app.core.grounding import build_vocabulary_hint
from app.core.models import CatalogItem

logger = logging.getLogger(__name__)

GOOGLE_HOST = "docs.google.com"
GOOGLE_PATH_PREFIX = "/spreadsheets/"
ALLOWED_CONTENT_TYPES = {
    "text/csv",
    "text/plain",
    "application/csv",
    "application/octet-stream",
}


class GoogleSheetsCatalogProvider:
    """Скачивает CSV-выгрузку листа, кэширует и переживает сбои Google."""

    def __init__(
        self,
        tenant_id: str,
        url: str,
        cache_dir: Path,
        *,
        ttl_sec: int = 300,
        timeout_sec: int = 10,
        max_bytes: int = 5 * 1024 * 1024,
        retry_delay: float = 0.2,
        columns: dict[str, str] | None = None,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        self.tenant_id = tenant_id
        self.url = url
        self.cache_path = Path(cache_dir) / f"{tenant_id}.csv"
        self.ttl_sec = ttl_sec
        self.timeout_sec = timeout_sec
        self.max_bytes = max_bytes
        self.retry_delay = retry_delay
        self.columns = dict(columns) if columns else None
        self._client = client
        self._owns_client = client is None
        self._lock = asyncio.Lock()
        self._items: list[CatalogItem] = []
        self._etag: str | None = None
        self._last_modified: str | None = None
        self._digest: str | None = None
        self._fetched_at = 0.0
        self._stale = False
        self._validate_url(url)

    @staticmethod
    def _validate_url(url: str) -> None:
        parsed = urlparse(url)
        if (
            parsed.scheme != "https"
            or parsed.hostname != GOOGLE_HOST
            or not parsed.path.startswith(GOOGLE_PATH_PREFIX)
        ):
            raise TenantConfigError(
                "catalog.source: нужна публичная CSV-ссылка "
                "https://docs.google.com/spreadsheets/d/<id>/export?format=csv"
            )

    def _get_client(self) -> httpx.AsyncClient:
        if self._client is None:
            self._client = httpx.AsyncClient(
                timeout=httpx.Timeout(self.timeout_sec),
                follow_redirects=True,
            )
        return self._client

    async def aclose(self) -> None:
        if self._client is not None and self._owns_client:
            await self._client.aclose()
            self._client = None

    async def get_items(self, tenant_id: str) -> list[CatalogItem]:
        await self._ensure_fresh()
        return list(self._items)

    async def get_vocabulary_hint(self, tenant_id: str, max_chars: int = 400) -> str:
        return build_vocabulary_hint(await self.get_items(tenant_id), max_chars)

    async def refresh(self, force: bool = True) -> list[CatalogItem]:
        async with self._lock:
            await self._refresh_locked(force=force)
        return list(self._items)

    def snapshot(self) -> dict:
        return {
            "tenant_id": self.tenant_id,
            "items": len(self._items),
            "age_sec": int(time.monotonic() - self._fetched_at) if self._fetched_at else None,
            "stale": self._stale,
            "digest": (self._digest or "")[:12] or None,
        }

    async def _ensure_fresh(self) -> None:
        if self._items and time.monotonic() - self._fetched_at < self.ttl_sec:
            return
        async with self._lock:
            if self._items and time.monotonic() - self._fetched_at < self.ttl_sec:
                return
            await self._refresh_locked(force=False)

    async def _refresh_locked(self, *, force: bool) -> None:
        headers: dict[str, str] = {}
        if not force and self._etag:
            headers["If-None-Match"] = self._etag
        if not force and self._last_modified:
            headers["If-Modified-Since"] = self._last_modified

        try:
            response = await self._request(headers)
            if response.status_code == 304:
                self._fetched_at = time.monotonic()
                self._stale = False
                return
            if response.status_code in {401, 403, 404}:
                raise TenantConfigError(
                    "Google Sheets не отдал прайс: проверьте доступ «читатель по ссылке»"
                )
            response.raise_for_status()

            content_type = response.headers.get("content-type", "").split(";")[0].strip().lower()
            if content_type == "text/html":
                raise TenantConfigError(
                    "Google Sheets вернул страницу входа: откройте доступ по ссылке"
                )
            if content_type and content_type not in ALLOWED_CONTENT_TYPES:
                raise TenantConfigError(f"Google Sheets вернул неожиданный тип {content_type!r}")
            if len(response.content) > self.max_bytes:
                raise TenantConfigError(
                    f"Прайс больше {self.max_bytes // (1024 * 1024)} МБ"
                )

            digest = hashlib.sha256(response.content).hexdigest()
            if not force and digest == self._digest and self._items:
                self._fetched_at = time.monotonic()
                self._stale = False
                self._remember_headers(response)
                return

            text = response.content.decode("utf-8-sig")
            items = parse_catalog_csv(
                text,
                f"Google Sheets ({self.tenant_id})",
                columns=self.columns,
            )
            self._write_cache(response.content)
            self._items = items
            self._digest = digest
            self._remember_headers(response)
            self._fetched_at = time.monotonic()
            self._stale = False
            logger.info(
                "прайс Google Sheets обновлён",
                extra={"tenant_id": self.tenant_id, "items": len(items)},
            )
        except Exception as exc:  # noqa: BLE001 - любой сбой источника не должен ломать заказы
            self._use_fallback(exc)

    async def _request(self, headers: dict[str, str]) -> httpx.Response:
        client = self._get_client()
        last_error: Exception | None = None
        for attempt in range(3):
            try:
                response = await client.get(self.url, headers=headers)
                if response.status_code in {429, 500, 502, 503, 504} and attempt < 2:
                    await asyncio.sleep(self.retry_delay * (2**attempt))
                    continue
                return response
            except httpx.HTTPError as exc:
                last_error = exc
                if attempt < 2:
                    await asyncio.sleep(self.retry_delay * (2**attempt))
        raise TenantConfigError(f"Google Sheets недоступен: {last_error}")

    def _remember_headers(self, response: httpx.Response) -> None:
        self._etag = response.headers.get("etag") or self._etag
        self._last_modified = response.headers.get("last-modified") or self._last_modified

    def _write_cache(self, content: bytes) -> None:
        self.cache_path.parent.mkdir(parents=True, exist_ok=True)
        temporary = self.cache_path.with_suffix(self.cache_path.suffix + ".tmp")
        temporary.write_bytes(content)
        os.replace(temporary, self.cache_path)

    def _read_cache(self) -> list[CatalogItem] | None:
        if not self.cache_path.is_file():
            return None
        try:
            text = self.cache_path.read_text(encoding="utf-8")
            return parse_catalog_csv(
                text,
                f"кэш прайса ({self.tenant_id})",
                columns=self.columns,
            )
        except Exception:  # noqa: BLE001 - битый кэш равнозначен его отсутствию
            return None

    def _use_fallback(self, exc: Exception) -> None:
        cached = self._read_cache()
        if cached is None:
            if isinstance(exc, TenantConfigError):
                raise exc
            raise TenantConfigError(f"Не удалось загрузить прайс: {exc}") from exc
        self._items = cached
        self._stale = True
        self._fetched_at = time.monotonic()
        logger.warning(
            "использую последний удачный кэш прайса",
            extra={"tenant_id": self.tenant_id, "error": str(exc)[:200]},
        )
