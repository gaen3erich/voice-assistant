"""Сервис MAX: фильтрация, идемпотентность, очередь и аудио (ADR-0017)."""

from __future__ import annotations

import pytest

from app.adapters.max.models import MaxUpdate
from app.adapters.max.service import MaxService
from app.config import PROJECT_ROOT, Settings
from app.core.errors import QueueFullError
from app.core.models import Channel
from app.core.tenants import TenantRegistry


class FakeStore:
    def __init__(self) -> None:
        self.jobs: dict[tuple[str, str | None], object] = {}
        self.deleted: list[str] = []

    async def create_or_get(self, job):
        key = (job.tenant_id, job.idempotency_key)
        if key in self.jobs:
            return self.jobs[key], False
        self.jobs[key] = job
        return job, True

    async def delete(self, job_id: str) -> None:
        self.deleted.append(job_id)
        for key, job in list(self.jobs.items()):
            if job.job_id == job_id:
                del self.jobs[key]


class FakeRunner:
    def __init__(self) -> None:
        self.accept = True
        self.submitted: list = []

    def can_accept(self) -> bool:
        return self.accept

    def submit(self, pending) -> None:
        if not self.accept:
            raise QueueFullError()
        self.submitted.append(pending)


class FakeClient:
    def __init__(self) -> None:
        self.messages: list[tuple[str, str, list | None]] = []
        self.downloads: list[str] = []

    async def send_message(self, chat_id, text, attachments=None) -> None:
        self.messages.append((chat_id, text, attachments))

    async def download_audio(self, url, destination, max_bytes):
        destination.write_bytes(b"audio")
        self.downloads.append(url)
        return destination


class FakeClients:
    def __init__(self) -> None:
        self.client = FakeClient()

    def get(self, tenant_id: str) -> FakeClient:
        return self.client

    async def aclose(self) -> None:
        return None


class FakeUploadClient(FakeClient):
    pass


def make_tenant():
    tenant = TenantRegistry(PROJECT_ROOT / "tenants").load("demo").model_copy(deep=True)
    tenant.channels.max.enabled = True
    tenant.channels.max.allowed_chat_ids = ["99"]
    return tenant


def make_update(**overrides):
    payload = {
        "update_type": "message_created",
        "message": {
            "sender": {"user_id": 7, "is_bot": False},
            "recipient": {"chat_id": 99},
            "body": {"mid": "m1", "text": "Два стола", "attachments": []},
        },
    }
    payload.update(overrides)
    return MaxUpdate.model_validate(payload)


async def test_text_message_creates_max_job(tmp_path) -> None:
    settings = Settings(
        app_env="test",
        tenants_dir=PROJECT_ROOT / "tenants",
        state_db_path=tmp_path / "state.db",
        artifacts_dir=tmp_path / "artifacts",
        tmp_dir=tmp_path / "tmp",
        catalog_cache_dir=tmp_path / "catalog_cache",
    )
    store, runner, clients = FakeStore(), FakeRunner(), FakeClients()
    service = MaxService(
        registry=TenantRegistry(PROJECT_ROOT / "tenants"),
        store=store,
        runner=runner,
        clients=clients,
        settings=settings,
    )

    await service.handle_update(make_tenant(), make_update())

    assert len(runner.submitted) == 1
    pending = runner.submitted[0]
    assert pending.job.channel is Channel.MAX
    assert pending.job.chat_id == "99"
    assert pending.request.text_input == "Два стола"
    assert pending.audio_path is None


async def test_duplicate_mid_is_ignored(tmp_path) -> None:
    settings = Settings(
        app_env="test",
        tenants_dir=PROJECT_ROOT / "tenants",
        state_db_path=tmp_path / "state.db",
        artifacts_dir=tmp_path / "artifacts",
        tmp_dir=tmp_path / "tmp",
        catalog_cache_dir=tmp_path / "catalog_cache",
    )
    store, runner, clients = FakeStore(), FakeRunner(), FakeClients()
    service = MaxService(
        registry=TenantRegistry(PROJECT_ROOT / "tenants"),
        store=store,
        runner=runner,
        clients=clients,
        settings=settings,
    )
    tenant = make_tenant()
    await service.handle_update(tenant, make_update())
    await service.handle_update(tenant, make_update())
    assert len(runner.submitted) == 1


async def test_queue_full_removes_reserved_job(tmp_path) -> None:
    settings = Settings(
        app_env="test",
        tenants_dir=PROJECT_ROOT / "tenants",
        state_db_path=tmp_path / "state.db",
        artifacts_dir=tmp_path / "artifacts",
        tmp_dir=tmp_path / "tmp",
        catalog_cache_dir=tmp_path / "catalog_cache",
    )
    store, runner, clients = FakeStore(), FakeRunner(), FakeClients()
    runner.accept = False
    service = MaxService(
        registry=TenantRegistry(PROJECT_ROOT / "tenants"),
        store=store,
        runner=runner,
        clients=clients,
        settings=settings,
    )
    with pytest.raises(QueueFullError):
        await service.handle_update(make_tenant(), make_update())
    assert store.jobs == {}
    assert len(store.deleted) == 1


async def test_foreign_chat_is_ignored(tmp_path) -> None:
    settings = Settings(
        app_env="test",
        tenants_dir=PROJECT_ROOT / "tenants",
        state_db_path=tmp_path / "state.db",
        artifacts_dir=tmp_path / "artifacts",
        tmp_dir=tmp_path / "tmp",
        catalog_cache_dir=tmp_path / "catalog_cache",
    )
    store, runner, clients = FakeStore(), FakeRunner(), FakeClients()
    service = MaxService(
        registry=TenantRegistry(PROJECT_ROOT / "tenants"),
        store=store,
        runner=runner,
        clients=clients,
        settings=settings,
    )
    update = make_update()
    update.message.recipient.chat_id = 100
    await service.handle_update(make_tenant(), update)
    assert runner.submitted == []
    assert clients.client.messages == []


async def test_audio_attachment_downloads_to_tmp(tmp_path) -> None:
    settings = Settings(
        app_env="test",
        tenants_dir=PROJECT_ROOT / "tenants",
        state_db_path=tmp_path / "state.db",
        artifacts_dir=tmp_path / "artifacts",
        tmp_dir=tmp_path / "tmp",
        catalog_cache_dir=tmp_path / "catalog_cache",
    )
    store, runner, clients = FakeStore(), FakeRunner(), FakeClients()
    service = MaxService(
        registry=TenantRegistry(PROJECT_ROOT / "tenants"),
        store=store,
        runner=runner,
        clients=clients,
        settings=settings,
    )
    update = MaxUpdate.model_validate(
        {
            "update_type": "message_created",
            "message": {
                "sender": {"user_id": 7, "is_bot": False},
                "recipient": {"chat_id": 99},
                "body": {
                    "mid": "m-audio",
                    "attachments": [
                        {"type": "audio", "payload": {"url": "https://fu.oneme.ru/a.mp3"}}
                    ],
                },
            },
        }
    )
    await service.handle_update(make_tenant(), update)
    pending = runner.submitted[0]
    assert pending.audio_path is not None
    assert pending.audio_path.read_bytes() == b"audio"
    assert pending.request.text_input is None
    pending.audio_path.unlink()


async def test_bot_started_sends_greeting(tmp_path) -> None:
    settings = Settings(
        app_env="test",
        tenants_dir=PROJECT_ROOT / "tenants",
        state_db_path=tmp_path / "state.db",
        artifacts_dir=tmp_path / "artifacts",
        tmp_dir=tmp_path / "tmp",
        catalog_cache_dir=tmp_path / "catalog_cache",
    )
    store, runner, clients = FakeStore(), FakeRunner(), FakeClients()
    service = MaxService(
        registry=TenantRegistry(PROJECT_ROOT / "tenants"),
        store=store,
        runner=runner,
        clients=clients,
        settings=settings,
    )
    update = MaxUpdate.model_validate(
        {"update_type": "bot_started", "chat_id": 99, "user": {"user_id": 7}}
    )
    await service.handle_update(make_tenant(), update)
    assert clients.client.messages
    assert runner.submitted == []
