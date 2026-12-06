"""Периодическое обновление прайсов из внешних источников (ADR-0018)."""

from __future__ import annotations

import asyncio
import logging

from app.adapters.catalog.registry import TenantCatalogProvider

logger = logging.getLogger(__name__)


async def catalog_sync_loop(catalog: TenantCatalogProvider, interval_sec: int) -> None:
    """Раз в `interval_sec` обновляет Google Sheets-прайсы; ошибки только логирует."""
    while True:
        await asyncio.sleep(interval_sec)
        try:
            results = await catalog.refresh_all()
            if results:
                logger.info("фоновая синхронизация прайсов", extra={"tenants": len(results)})
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 - цикл не должен умирать из-за одного сбоя
            logger.exception("ошибка фоновой синхронизации прайсов")
