"""Связка зависимостей приложения, доступная HTTP-слою."""

from __future__ import annotations

from dataclasses import dataclass

from app.adapters.channels.auth import LoginRateLimiter, SessionSigner
from app.config import Settings
from app.core.tenants import TenantRegistry
from app.jobs.runner import JobRunner
from app.storage.sqlite_repo import SqliteJobStore


@dataclass
class AppContext:
    settings: Settings
    registry: TenantRegistry
    store: SqliteJobStore
    runner: JobRunner
    signer: SessionSigner
    limiter: LoginRateLimiter
