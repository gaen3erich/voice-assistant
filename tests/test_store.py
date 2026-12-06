"""SQLite-хранилище задач: идемпотентность, этапы, TTL, перезапуск."""

from __future__ import annotations

import uuid
from datetime import timedelta

from app.core.models import JobRecord, JobStage, JobStatus
from app.storage.sqlite_repo import SqliteJobStore, utcnow


def make_job(tenant_id: str = "demo", key: str | None = "key-1") -> JobRecord:
    now = utcnow()
    return JobRecord(
        job_id=uuid.uuid4().hex,
        tenant_id=tenant_id,
        idempotency_key=key,
        created_at=now,
        updated_at=now,
    )


async def test_create_and_read(tmp_path) -> None:
    store = SqliteJobStore(tmp_path / "state.db")
    await store.init()
    job = make_job()
    stored, created = await store.create_or_get(job)
    assert created and stored.job_id == job.job_id
    assert (await store.get(job.job_id)).status is JobStatus.QUEUED


async def test_idempotency_returns_existing(tmp_path) -> None:
    store = SqliteJobStore(tmp_path / "state.db")
    await store.init()
    first, created = await store.create_or_get(make_job(key="same"))
    assert created
    second, created = await store.create_or_get(make_job(key="same"))
    assert not created
    assert second.job_id == first.job_id


async def test_idempotency_scoped_by_tenant(tmp_path) -> None:
    store = SqliteJobStore(tmp_path / "state.db")
    await store.init()
    first, _ = await store.create_or_get(make_job(tenant_id="demo", key="same"))
    second, created = await store.create_or_get(make_job(tenant_id="other", key="same"))
    assert created
    assert second.job_id != first.job_id


async def test_without_idempotency_key_always_creates(tmp_path) -> None:
    store = SqliteJobStore(tmp_path / "state.db")
    await store.init()
    first, _ = await store.create_or_get(make_job(key=None))
    second, created = await store.create_or_get(make_job(key=None))
    assert created
    assert first.job_id != second.job_id


async def test_stage_and_complete(tmp_path) -> None:
    store = SqliteJobStore(tmp_path / "state.db")
    await store.init()
    job, _ = await store.create_or_get(make_job())
    await store.set_stage(job.job_id, JobStage.TRANSCRIBING)
    record = await store.get(job.job_id)
    assert record.stage is JobStage.TRANSCRIBING
    assert record.status is JobStatus.RUNNING

    expires = utcnow() + timedelta(hours=24)
    await store.complete(
        job.job_id,
        transcript="Два стола",
        summary_text="КП на 2000",
        warnings=["Проверьте цену"],
        artifact_filename="KP.pdf",
        artifact_path=str(tmp_path / "KP.pdf"),
        expires_at=expires,
    )
    done = await store.get(job.job_id)
    assert done.status is JobStatus.COMPLETED
    assert done.stage is JobStage.DONE
    assert done.transcript == "Два стола"
    assert done.summary_text == "КП на 2000"
    assert done.warnings == ["Проверьте цену"]
    assert done.expires_at is not None


async def test_fail_and_interrupted(tmp_path) -> None:
    store = SqliteJobStore(tmp_path / "state.db")
    await store.init()
    job, _ = await store.create_or_get(make_job())
    await store.fail(job.job_id, error="Не вышло", error_code="extraction_error")
    failed = await store.get(job.job_id)
    assert failed.status is JobStatus.FAILED
    assert failed.error_code == "extraction_error"

    queued, _ = await store.create_or_get(make_job(key="q"))
    interrupted = await store.fail_interrupted()
    assert [job.job_id for job in interrupted] == [queued.job_id]
    assert (await store.get(queued.job_id)).status is JobStatus.FAILED


async def test_expire_before(tmp_path) -> None:
    store = SqliteJobStore(tmp_path / "state.db")
    await store.init()
    job, _ = await store.create_or_get(make_job())
    await store.complete(
        job.job_id,
        transcript="т",
        summary_text="s",
        warnings=[],
        artifact_filename="KP.pdf",
        artifact_path=str(tmp_path / "KP.pdf"),
        expires_at=utcnow() - timedelta(hours=1),
    )
    expired = await store.expire_before(utcnow())
    assert len(expired) == 1
    record = await store.get(job.job_id)
    assert record.status is JobStatus.EXPIRED
    assert record.artifact_path is None
