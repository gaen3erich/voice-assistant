"""Подписка MAX-бота на webhook (ADR-0017).

Запуск: python -m app.cli.max_subscribe --tenant demo [--url https://...]
"""

from __future__ import annotations

import argparse
import asyncio
import os

from app.adapters.max.client import MaxApiClient
from app.config import get_settings
from app.core.tenants import TenantRegistry


async def run(tenant_id: str, url: str | None) -> int:
    settings = get_settings()
    tenant = TenantRegistry(settings.tenants_dir).load(tenant_id)
    token = tenant.max_token()
    secret = tenant.max_webhook_secret()
    if not token:
        print(f"Нет токена: {tenant.max_token_env_name}")
        return 1
    if not secret:
        print(f"Нет секрета: {tenant.max_webhook_secret_env_name}")
        return 1
    webhook_url = url or f"https://{os.environ.get('DOMAIN', '')}/webhooks/max/{tenant_id}"
    if "://" not in webhook_url or "None" in webhook_url:
        print("Укажите --url или DOMAIN в окружении")
        return 1

    client = MaxApiClient(
        token,
        base_url=settings.max_base_url,
        timeout_sec=settings.max_http_timeout_sec,
        ca_bundle=settings.max_ca_bundle,
    )
    try:
        await client.subscribe(webhook_url, secret)
        print(f"подписка создана: {webhook_url}")
    finally:
        await client.aclose()
    return 0


def main() -> None:
    parser = argparse.ArgumentParser(description="Подписать MAX-бота на webhook")
    parser.add_argument("--tenant", required=True)
    parser.add_argument("--url", help="полный URL webhook; по умолчанию из DOMAIN")
    args = parser.parse_args()
    raise SystemExit(asyncio.run(run(args.tenant, args.url)))


if __name__ == "__main__":
    main()
