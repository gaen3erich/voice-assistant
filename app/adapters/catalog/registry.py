"""Каталог прайсов по тенантам: CSV-файл или Google Sheets (ADR-0018)."""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any

import httpx

from app.adapters.catalog.csv_loader import CsvCatalogProvider
from app.adapters.catalog.google_sheets import GoogleSheetsCatalogProvider
from app.config import PROJECT_ROOT
from app.core.errors import TenantConfigError
from app.core.models import CatalogItem
from app.core.tenants import TenantConfig, TenantRegistry

logger = logging.getLogger(__name__)

SUPPORTED_TYPES = {"csv", "google_sheets_csv"}


class TenantCatalogProvider:
    def __init__(
        self,
        registry: TenantRegistry,
        *,
        cache_dir: Path | None = None,
        refresh_sec: int = 300,
        http_client: httpx.AsyncClient | None = None,
    ) -> None:
        self.registry = registry
        self.cache_dir = Path(cache_dir or PROJECT_ROOT / "var" / "catalog_cache")
        self.refresh_sec = refresh_sec
        self.http_client = http_client
        self._providers: dict[str, tuple[tuple[str, str, str], Any]] = {}

    async def get_items(self, tenant_id: str) -> list[CatalogItem]:
        provider = await self._provider_for(tenant_id)
        return await provider.get_items(tenant_id)

    async def get_vocabulary_hint(self, tenant_id: str, max_chars: int = 400) -> str:
        provider = await self._provider_for(tenant_id)
        return await provider.get_vocabulary_hint(tenant_id, max_chars)

    async def refresh(self, tenant_id: str, *, force: bool = True) -> dict:
        provider = await self._provider_for(tenant_id)
        refresh = getattr(provider, "refresh", None)
        if refresh is None:
            return {"tenant_id": tenant_id, "type": "csv", "items": len(await provider.get_items(tenant_id))}
        await refresh(force=force)
        snapshot = getattr(provider, "snapshot", None)
        return snapshot() if snapshot else {"tenant_id": tenant_id}

    async def refresh_all(self, *, force: bool = True) -> list[dict]:
        results: list[dict] = []
        for tenant_id in self.registry.tenant_ids():
            try:
                tenant = self.registry.load(tenant_id)
                if tenant.catalog.type != "google_sheets_csv":
                    continue
                results.append(await self.refresh(tenant_id, force=force))
            except Exception as exc:  # noqa: BLE001 - один сломанный лист не должен ронять остальные
                logger.warning(
                    "не удалось обновить прайс",
                    extra={"tenant_id": tenant_id, "error": str(exc)[:200]},
                )
        return results

    async def aclose(self) -> None:
        for _, provider in self._providers.values():
            close = getattr(provider, "aclose", None)
            if close is not None:
                await close()
        self._providers.clear()

    async def _provider_for(self, tenant_id: str) -> Any:
        tenant = self.registry.load(tenant_id)
        if tenant.catalog.type not in SUPPORTED_TYPES:
            raise TenantConfigError(
                f"Тип прайса {tenant.catalog.type!r} не поддержан "
                "(доступны csv и google_sheets_csv)"
            )

        key = (
            tenant.catalog.type,
            tenant.catalog.source,
            json.dumps(tenant.catalog.columns or {}, sort_keys=True, ensure_ascii=False),
        )
        cached = self._providers.get(tenant_id)
        if cached and cached[0] == key:
            return cached[1]
        if cached:
            close = getattr(cached[1], "aclose", None)
            if close is not None:
                await close()

        provider = self._build(tenant)
        self._providers[tenant_id] = (key, provider)
        return provider

    def _build(self, tenant: TenantConfig) -> Any:
        if tenant.catalog.type == "csv":
            return CsvCatalogProvider(
                tenant.catalog_path(),
                columns=tenant.catalog.columns,
            )
        return GoogleSheetsCatalogProvider(
            tenant.tenant_id,
            tenant.catalog.source,
            self.cache_dir,
            ttl_sec=self.refresh_sec,
            columns=tenant.catalog.columns,
            client=self.http_client,
        )
