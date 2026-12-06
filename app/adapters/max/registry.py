"""Клиенты MAX по тенантам: токен и CA-bundle (ADR-0017)."""

from __future__ import annotations

import logging

from app.adapters.max.client import MaxApiClient
from app.config import Settings
from app.core.errors import MaxAuthError
from app.core.tenants import TenantRegistry

logger = logging.getLogger(__name__)


class MaxClientRegistry:
    def __init__(self, registry: TenantRegistry, settings: Settings) -> None:
        self.registry = registry
        self.settings = settings
        self._clients: dict[tuple[str, str], MaxApiClient] = {}

    def get(self, tenant_id: str) -> MaxApiClient:
        tenant = self.registry.load(tenant_id)
        token = tenant.max_token()
        if not token:
            raise MaxAuthError(
                f"Не задан токен MAX: переменная {tenant.max_token_env_name}"
            )
        key = (tenant_id, token)
        client = self._clients.get(key)
        if client is None:
            client = MaxApiClient(
                token,
                base_url=self.settings.max_base_url,
                timeout_sec=self.settings.max_http_timeout_sec,
                upload_timeout_sec=self.settings.max_upload_timeout_sec,
                ca_bundle=self.settings.max_ca_bundle,
            )
            self._clients[key] = client
        return client

    async def aclose(self) -> None:
        for client in self._clients.values():
            await client.aclose()
        self._clients.clear()
