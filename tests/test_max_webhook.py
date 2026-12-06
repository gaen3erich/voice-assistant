"""Webhook MAX: секрет, allow-list и постановка задачи (ADR-0017)."""

from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from app.config import Settings
from app.jobs.runner import JobRunner
from app.main import create_app

from tests.conftest import FakeLLM, FakeRenderer, FakeSTT

SECRET = "s3cret"


class FakeMaxClient:
    def __init__(self) -> None:
        self.messages: list[str] = []
        self.documents: list[str] = []

    async def send_message(self, chat_id, text, attachments=None) -> None:
        self.messages.append(text)

    async def send_document(self, chat_id, content, filename, text, mime="application/pdf") -> None:
        self.documents.append(filename)


class FakeMaxClients:
    def __init__(self) -> None:
        self.client = FakeMaxClient()

    def get(self, tenant_id: str) -> FakeMaxClient:
        return self.client

    async def aclose(self) -> None:
        return None


def make_settings(tmp_path: Path) -> Settings:
    tenant_dir = tmp_path / "maxdemo"
    tenant_dir.mkdir()
    (tenant_dir / "tenant.yaml").write_text(
        "\n".join(
            [
                "tenant_id: maxdemo",
                "company_name: Тест",
                "catalog:",
                "  type: csv",
                "  source: catalog.csv",
                "channels:",
                "  max:",
                "    enabled: true",
                '    allowed_chat_ids: ["99"]',
            ]
        ),
        encoding="utf-8",
    )
    (tenant_dir / "catalog.csv").write_text(
        "sku,name,price\nST-100,Стол,1000\n", encoding="utf-8"
    )
    return Settings(
        app_env="test",
        log_level="WARNING",
        tenants_dir=tmp_path,
        state_db_path=tmp_path / "state.db",
        artifacts_dir=tmp_path / "artifacts",
        tmp_dir=tmp_path / "tmp",
        catalog_cache_dir=tmp_path / "catalog_cache",
        session_secret="test-session-secret",
        cookie_secure=False,
        nexara_api_key="test",
        llm_api_key="test",
        max_audio_duration_sec=10,
        max_audio_mb=5,
    )


def payload(text: str = "Два стола") -> dict:
    return {
        "update_type": "message_created",
        "message": {
            "sender": {"user_id": 7, "is_bot": False},
            "recipient": {"chat_id": 99},
            "body": {"mid": "m1", "text": text, "attachments": []},
        },
    }


def build_app(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("TENANT_MAXDEMO_MAX_WEBHOOK_SECRET", SECRET)
    monkeypatch.setenv("TENANT_MAXDEMO_MAX_TOKEN", "token")
    settings = make_settings(tmp_path)
    clients = FakeMaxClients()
    app = create_app(
        settings,
        stt=FakeSTT("Два стола"),
        llm=FakeLLM(),
        renderer=FakeRenderer(),
        max_clients=clients,
    )
    return app, clients


def test_webhook_rejects_wrong_secret(tmp_path, monkeypatch) -> None:
    app, _ = build_app(tmp_path, monkeypatch)
    with TestClient(app) as client:
        response = client.post(
            "/webhooks/max/maxdemo",
            headers={"X-Max-Bot-Api-Secret": "wrong"},
            json=payload(),
        )
    assert response.status_code == 403


def test_webhook_requires_secret_header(tmp_path, monkeypatch) -> None:
    app, _ = build_app(tmp_path, monkeypatch)
    with TestClient(app) as client:
        response = client.post("/webhooks/max/maxdemo", json=payload())
    assert response.status_code == 403


def test_webhook_rejects_unknown_tenant(tmp_path, monkeypatch) -> None:
    app, _ = build_app(tmp_path, monkeypatch)
    with TestClient(app) as client:
        response = client.post(
            "/webhooks/max/nope",
            headers={"X-Max-Bot-Api-Secret": SECRET},
            json=payload(),
        )
    assert response.status_code == 404


def test_webhook_accepts_text_and_completes_job(tmp_path, monkeypatch) -> None:
    app, clients = build_app(tmp_path, monkeypatch)
    with TestClient(app) as client:
        response = client.post(
            "/webhooks/max/maxdemo",
            headers={"X-Max-Bot-Api-Secret": SECRET},
            json=payload(),
        )
        assert response.status_code == 200
        # Задача выполняется в фоне; TestClient держит event loop живым.
        import time

        for _ in range(50):
            if clients.client.documents:
                break
            time.sleep(0.05)
    assert clients.client.documents


def test_webhook_duplicate_is_idempotent(tmp_path, monkeypatch) -> None:
    app, _ = build_app(tmp_path, monkeypatch)
    with TestClient(app) as client:
        first = client.post(
            "/webhooks/max/maxdemo",
            headers={"X-Max-Bot-Api-Secret": SECRET},
            json=payload(),
        )
        second = client.post(
            "/webhooks/max/maxdemo",
            headers={"X-Max-Bot-Api-Secret": SECRET},
            json=payload(),
        )
    assert first.status_code == 200
    assert second.status_code == 200


def test_webhook_returns_503_when_queue_full(tmp_path, monkeypatch) -> None:
    app, _ = build_app(tmp_path, monkeypatch)
    with TestClient(app) as client:
        app.state.ctx.runner.can_accept = lambda: False  # type: ignore[method-assign]
        response = client.post(
            "/webhooks/max/maxdemo",
            headers={"X-Max-Bot-Api-Secret": SECRET},
            json=payload(),
        )
    assert response.status_code == 503
