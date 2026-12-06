"""Состояние задач в SQLite: идемпотентность, этапы, TTL (ADR-0009).

Байты PDF здесь не хранятся — только путь к файлу на диске.
"""

from __future__ import annotations

import json
import sqlite3
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from pathlib import Path

import aiosqlite

from app.core.models import Channel, JobRecord, JobStage, JobStatus

SCHEMA = """
CREATE TABLE IF NOT EXISTS jobs (
    job_id             TEXT PRIMARY KEY,
    tenant_id          TEXT NOT NULL,
    idempotency_key    TEXT,
    channel            TEXT NOT NULL DEFAULT 'pwa',
    chat_id            TEXT,
    doc_type           TEXT NOT NULL,
    status             TEXT NOT NULL,
    stage              TEXT NOT NULL,
    transcript         TEXT,
    summary_text       TEXT,
    warnings           TEXT NOT NULL DEFAULT '[]',
    error              TEXT,
    error_code         TEXT,
    artifact_filename  TEXT,
    artifact_path      TEXT,
    created_at         TEXT NOT NULL,
    updated_at         TEXT NOT NULL,
    expires_at         TEXT
);
CREATE UNIQUE INDEX IF NOT EXISTS ux_jobs_tenant_idempotency
    ON jobs(tenant_id, idempotency_key)
    WHERE idempotency_key IS NOT NULL;
CREATE INDEX IF NOT EXISTS ix_jobs_expires_at ON jobs(expires_at);
"""


def utcnow() -> datetime:
    return datetime.now(UTC)


class SqliteJobStore:
    def __init__(self, db_path: Path) -> None:
        self.db_path = Path(db_path)

    async def init(self) -> None:
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        async with aiosqlite.connect(self.db_path) as db:
            await db.execute("PRAGMA journal_mode=WAL")
            await db.execute("PRAGMA busy_timeout=5000")
            await db.executescript(SCHEMA)
            await self._ensure_columns(db)
            await db.commit()

    @staticmethod
    async def _ensure_columns(db: aiosqlite.Connection) -> None:
        """Догоняющая миграция: `CREATE TABLE IF NOT EXISTS` не добавляет новые колонки."""
        cursor = await db.execute("PRAGMA table_info(jobs)")
        existing = {row[1] for row in await cursor.fetchall()}
        if "summary_text" not in existing:
            await db.execute("ALTER TABLE jobs ADD COLUMN summary_text TEXT")
        if "channel" not in existing:
            await db.execute("ALTER TABLE jobs ADD COLUMN channel TEXT NOT NULL DEFAULT 'pwa'")
        if "chat_id" not in existing:
            await db.execute("ALTER TABLE jobs ADD COLUMN chat_id TEXT")

    @asynccontextmanager
    async def _connect(self):
        db = await aiosqlite.connect(self.db_path)
        try:
            db.row_factory = aiosqlite.Row
            await db.execute("PRAGMA busy_timeout=5000")
            yield db
        finally:
            await db.close()

    async def create_or_get(self, job: JobRecord) -> tuple[JobRecord, bool]:
        async with self._connect() as db:
            try:
                await db.execute(
                    """
                    INSERT INTO jobs (
                        job_id, tenant_id, idempotency_key, channel, chat_id, doc_type,
                        status, stage, transcript, summary_text, warnings, error, error_code,
                        artifact_filename, artifact_path, created_at, updated_at, expires_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        job.job_id,
                        job.tenant_id,
                        job.idempotency_key,
                        job.channel.value,
                        job.chat_id,
                        job.doc_type.value,
                        job.status.value,
                        job.stage.value,
                        job.transcript,
                        job.summary_text,
                        json.dumps(job.warnings, ensure_ascii=False),
                        job.error,
                        job.error_code,
                        job.artifact_filename,
                        job.artifact_path,
                        job.created_at.isoformat(),
                        job.updated_at.isoformat(),
                        job.expires_at.isoformat() if job.expires_at else None,
                    ),
                )
                await db.commit()
                return job, True
            except sqlite3.IntegrityError:
                await db.rollback()
                if not job.idempotency_key:
                    raise
                existing = await self._get_by_idempotency(db, job.tenant_id, job.idempotency_key)
                if existing is None:
                    raise
                return existing, False

    async def get(self, job_id: str) -> JobRecord | None:
        async with self._connect() as db:
            cursor = await db.execute("SELECT * FROM jobs WHERE job_id = ?", (job_id,))
            row = await cursor.fetchone()
        return _to_record(row) if row else None

    async def set_stage(self, job_id: str, stage: JobStage) -> None:
        async with self._connect() as db:
            await db.execute(
                "UPDATE jobs SET stage = ?, status = ?, updated_at = ? WHERE job_id = ?",
                (stage.value, JobStatus.RUNNING.value, utcnow().isoformat(), job_id),
            )
            await db.commit()

    async def complete(
        self,
        job_id: str,
        *,
        transcript: str,
        summary_text: str,
        warnings: list[str],
        artifact_filename: str,
        artifact_path: str,
        expires_at: datetime,
    ) -> None:
        async with self._connect() as db:
            await db.execute(
                """
                UPDATE jobs
                   SET status = ?, stage = ?, transcript = ?, summary_text = ?, warnings = ?,
                       artifact_filename = ?, artifact_path = ?, expires_at = ?,
                       error = NULL, error_code = NULL, updated_at = ?
                 WHERE job_id = ?
                """,
                (
                    JobStatus.COMPLETED.value,
                    JobStage.DONE.value,
                    transcript,
                    summary_text,
                    json.dumps(warnings, ensure_ascii=False),
                    artifact_filename,
                    artifact_path,
                    expires_at.isoformat(),
                    utcnow().isoformat(),
                    job_id,
                ),
            )
            await db.commit()

    async def fail(self, job_id: str, *, error: str, error_code: str) -> None:
        async with self._connect() as db:
            await db.execute(
                """
                UPDATE jobs
                   SET status = ?, error = ?, error_code = ?, updated_at = ?
                 WHERE job_id = ?
                """,
                (JobStatus.FAILED.value, error, error_code, utcnow().isoformat(), job_id),
            )
            await db.commit()

    async def fail_interrupted(self) -> list[JobRecord]:
        async with self._connect() as db:
            cursor = await db.execute(
                "SELECT * FROM jobs WHERE status IN (?, ?)",
                (JobStatus.QUEUED.value, JobStatus.RUNNING.value),
            )
            rows = await cursor.fetchall()
            interrupted = [_to_record(row) for row in rows]
            if rows:
                await db.execute(
                    """
                    UPDATE jobs
                       SET status = ?, error = ?, error_code = ?, updated_at = ?
                     WHERE status IN (?, ?)
                    """,
                    (
                        JobStatus.FAILED.value,
                        "Сервис перезапущен, задача прервана",
                        "interrupted",
                        utcnow().isoformat(),
                        JobStatus.QUEUED.value,
                        JobStatus.RUNNING.value,
                    ),
                )
                await db.commit()
            return interrupted

    async def delete(self, job_id: str) -> None:
        async with self._connect() as db:
            await db.execute("DELETE FROM jobs WHERE job_id = ?", (job_id,))
            await db.commit()

    async def expire_before(self, cutoff: datetime) -> list[JobRecord]:
        async with self._connect() as db:
            cursor = await db.execute(
                "SELECT * FROM jobs WHERE expires_at IS NOT NULL AND expires_at <= ?",
                (cutoff.isoformat(),),
            )
            rows = await cursor.fetchall()
            expired = [
                _to_record(row)
                for row in rows
                if row["status"] == JobStatus.COMPLETED.value
            ]
            if expired:
                await db.executemany(
                    "UPDATE jobs SET status = ?, artifact_path = NULL, updated_at = ? WHERE job_id = ?",
                    [
                        (JobStatus.EXPIRED.value, utcnow().isoformat(), record.job_id)
                        for record in expired
                    ],
                )
                await db.commit()
        return expired

    async def _get_by_idempotency(
        self, db: aiosqlite.Connection, tenant_id: str, key: str
    ) -> JobRecord | None:
        cursor = await db.execute(
            "SELECT * FROM jobs WHERE tenant_id = ? AND idempotency_key = ?",
            (tenant_id, key),
        )
        row = await cursor.fetchone()
        return _to_record(row) if row else None


def _to_record(row: aiosqlite.Row) -> JobRecord:
    return JobRecord(
        job_id=row["job_id"],
        tenant_id=row["tenant_id"],
        idempotency_key=row["idempotency_key"],
        channel=Channel(row["channel"] or Channel.PWA.value),
        chat_id=row["chat_id"],
        doc_type=row["doc_type"],
        status=row["status"],
        stage=row["stage"],
        transcript=row["transcript"],
        summary_text=row["summary_text"],
        warnings=json.loads(row["warnings"] or "[]"),
        error=row["error"],
        error_code=row["error_code"],
        artifact_filename=row["artifact_filename"],
        artifact_path=row["artifact_path"],
        created_at=datetime.fromisoformat(row["created_at"]),
        updated_at=datetime.fromisoformat(row["updated_at"]),
        expires_at=datetime.fromisoformat(row["expires_at"]) if row["expires_at"] else None,
    )
