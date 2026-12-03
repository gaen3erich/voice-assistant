"""Уборка просроченных артефактов (ADR-0009)."""

from __future__ import annotations

import asyncio
import logging
from pathlib import Path

from app.config import Settings
from app.storage.sqlite_repo import SqliteJobStore, utcnow

logger = logging.getLogger(__name__)


async def cleanup_expired(store: SqliteJobStore, settings: Settings) -> int:
    expired = await store.expire_before(utcnow())
    for record in expired:
        if record.artifact_path:
            Path(record.artifact_path).unlink(missing_ok=True)
    if expired:
        logger.info("артефакты истекли", extra={"count": len(expired)})
    return len(expired)


async def cleanup_loop(
    store: SqliteJobStore, settings: Settings, interval_sec: int = 3600
) -> None:
    while True:
        try:
            await cleanup_expired(store, settings)
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 - уборка не должна ронять сервис
            logger.exception("ошибка уборки артефактов")
        await asyncio.sleep(interval_sec)
