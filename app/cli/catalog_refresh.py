"""CLI принудительного обновления прайса (ADR-0018).

Запуск: python -m app.cli.catalog_refresh [--tenant demo]
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys

from app.adapters.catalog.registry import TenantCatalogProvider
from app.config import get_settings
from app.core.tenants import TenantRegistry


async def run(tenant_id: str | None) -> int:
    settings = get_settings()
    registry = TenantRegistry(settings.tenants_dir)
    catalog = TenantCatalogProvider(
        registry,
        cache_dir=settings.catalog_cache_dir,
        refresh_sec=settings.catalog_refresh_sec,
    )
    failures = 0
    try:
        targets = [tenant_id] if tenant_id else registry.tenant_ids()
        for target in targets:
            try:
                result = await catalog.refresh(target, force=True)
                print(json.dumps(result, ensure_ascii=False))
            except Exception as exc:  # noqa: BLE001 - CLI печатает все ошибки и продолжает
                failures += 1
                print(
                    json.dumps(
                        {"tenant_id": target, "error": str(exc)[:300]},
                        ensure_ascii=False,
                    ),
                    file=sys.stderr,
                )
    finally:
        await catalog.aclose()
    return 1 if failures else 0


def main() -> None:
    parser = argparse.ArgumentParser(description="Обновить прайс тенанта")
    parser.add_argument("--tenant", help="ID тенанта; без него обновляются все Google Sheets-прайсы")
    args = parser.parse_args()
    raise SystemExit(asyncio.run(run(args.tenant)))


if __name__ == "__main__":
    main()
