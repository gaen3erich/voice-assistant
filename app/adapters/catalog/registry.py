"""Каталог прайсов по тенантам: свой CSV-провайдер на каждого клиента."""

from __future__ import annotations

from app.adapters.catalog.csv_loader import CsvCatalogProvider
from app.core.errors import TenantConfigError
from app.core.models import CatalogItem
from app.core.tenants import TenantRegistry

SUPPORTED_TYPES = {"csv"}


class TenantCatalogProvider:
    def __init__(self, registry: TenantRegistry) -> None:
        self.registry = registry
        self._providers: dict[str, CsvCatalogProvider] = {}

    async def get_items(self, tenant_id: str) -> list[CatalogItem]:
        tenant = self.registry.load(tenant_id)
        if tenant.catalog.type not in SUPPORTED_TYPES:
            raise TenantConfigError(
                f"Тип прайса {tenant.catalog.type!r} пока не поддержан (этап 1: csv)"
            )
        provider = self._providers.get(tenant_id)
        if provider is None or provider.path != tenant.catalog_path():
            provider = CsvCatalogProvider(tenant.catalog_path())
            self._providers[tenant_id] = provider
        return await provider.get_items(tenant_id)

    async def get_vocabulary_hint(self, tenant_id: str, max_chars: int = 400) -> str:
        await self.get_items(tenant_id)  # прогреваем/валидируем провайдера и прайс
        provider = self._providers[tenant_id]
        return await provider.get_vocabulary_hint(tenant_id, max_chars)
