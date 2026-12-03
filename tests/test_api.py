"""HTTP-сценарий PWA: вход, задачи, артефакт, идемпотентность, CSRF."""

from __future__ import annotations

import math
import struct
import time
import wave

import pytest
from fastapi.testclient import TestClient

from app.core.errors import ExtractionError
from app.core.tenants import TenantRegistry
from app.main import create_app
from tests.conftest import FakeLLM, FakeRenderer, FakeSTT


def token(settings) -> str:
    return TenantRegistry(settings.tenants_dir).load("demo").pwa_token()


def build_client(settings, *, llm=None, renderer=None) -> TestClient:
    app = create_app(
        settings,
        stt=FakeSTT("Два стола"),
        llm=llm or FakeLLM(),
        renderer=renderer or FakeRenderer(),
    )
    return TestClient(app)


def login(client: TestClient, settings) -> None:
    response = client.post("/api/v1/pwa/demo/session", json={"token": token(settings)})
    assert response.status_code == 200


def wait_job(client: TestClient, job_id: str, timeout: float = 10.0) -> dict:
    deadline = time.time() + timeout
    last = {}
    while time.time() < deadline:
        response = client.get(f"/api/v1/pwa/demo/jobs/{job_id}")
        assert response.status_code == 200
        last = response.json()
        if last["status"] in {"completed", "failed"}:
            return last
        time.sleep(0.05)
    raise AssertionError(f"Задача не завершилась: {last}")


def make_wav(path, seconds: float = 0.5, rate: int = 16000) -> None:
    frames = bytearray()
    for index in range(int(seconds * rate)):
        frames += struct.pack("<h", int(4000 * math.sin(2 * math.pi * 220 * index / rate)))
    with wave.open(str(path), "wb") as writer:
        writer.setnchannels(1)
        writer.setsampwidth(2)
        writer.setframerate(rate)
        writer.writeframes(bytes(frames))


def test_health_ok(settings) -> None:
    with build_client(settings) as client:
        response = client.get("/health")
        assert response.status_code == 200
        body = response.json()
        assert body["status"] == "ok"
        assert body["tenants"] == ["demo"]


def test_root_redirects_to_single_tenant(settings) -> None:
    with build_client(settings) as client:
        response = client.get("/", follow_redirects=False)
        assert response.status_code == 307
        assert response.headers["location"] == "/pwa/demo"


def test_token_link_sets_cookie(settings) -> None:
    with build_client(settings) as client:
        response = client.get(f"/pwa/demo?token={token(settings)}", follow_redirects=False)
        assert response.status_code == 303
        assert response.headers["location"] == "/pwa/demo"
        assert "pwa_session_demo" in response.headers["set-cookie"]
        assert response.headers["cache-control"] == "no-store"


def test_session_requires_login(settings) -> None:
    with build_client(settings) as client:
        status = client.get("/api/v1/pwa/demo/session").json()
        assert status["authenticated"] is False
        response = client.post(
            "/api/v1/pwa/demo/jobs",
            data={"text_input": "Два стола"},
            headers={"X-Requested-With": "fetch"},
        )
        assert response.status_code == 401


def test_wrong_token_rejected(settings) -> None:
    with build_client(settings) as client:
        response = client.post("/api/v1/pwa/demo/session", json={"token": "wrong"})
        assert response.status_code == 401
        assert response.json()["error"]["code"] == "auth_error"


def test_text_job_end_to_end(settings) -> None:
    with build_client(settings) as client:
        login(client, settings)
        response = client.post(
            "/api/v1/pwa/demo/jobs",
            data={"text_input": "Два стола", "doc_type": "proposal"},
            headers={"X-Requested-With": "fetch", "Idempotency-Key": "job-key-1"},
        )
        assert response.status_code == 202
        job = response.json()
        assert job["status"] == "queued"

        final = wait_job(client, job["job_id"])
        assert final["status"] == "completed"
        assert final["summary"].startswith("КП")
        assert "artifact_url" in final

        artifact = client.get(final["artifact_url"])
        assert artifact.status_code == 200
        assert artifact.headers["content-type"] == "application/pdf"
        assert artifact.content.startswith(b"%PDF")


def test_idempotent_resubmit(settings) -> None:
    with build_client(settings) as client:
        login(client, settings)
        headers = {"X-Requested-With": "fetch", "Idempotency-Key": "same-key"}
        first = client.post(
            "/api/v1/pwa/demo/jobs", data={"text_input": "Два стола"}, headers=headers
        )
        assert first.status_code == 202
        second = client.post(
            "/api/v1/pwa/demo/jobs", data={"text_input": "Два стола"}, headers=headers
        )
        assert second.status_code == 200
        assert second.json()["job_id"] == first.json()["job_id"]


def test_csrf_header_required(settings) -> None:
    with build_client(settings) as client:
        login(client, settings)
        response = client.post("/api/v1/pwa/demo/jobs", data={"text_input": "Два стола"})
        assert response.status_code == 401


def test_audio_job(settings, tmp_path) -> None:
    source = tmp_path / "voice.wav"
    make_wav(source)
    with build_client(settings) as client:
        login(client, settings)
        with source.open("rb") as handle:
            response = client.post(
                "/api/v1/pwa/demo/jobs",
                files={"audio": ("voice.wav", handle, "audio/wav")},
                data={"doc_type": "proposal"},
                headers={"X-Requested-With": "fetch"},
            )
        assert response.status_code == 202
        final = wait_job(client, response.json()["job_id"])
        assert final["status"] == "completed"
        assert final["transcript"] == "Два стола"


def test_failed_job_reports_error(settings) -> None:
    class FailingLLM(FakeLLM):
        async def extract_proposal(self, transcript, candidate_items, system_override=None):
            raise ExtractionError("Не разобрал сообщение")

    with build_client(settings, llm=FailingLLM()) as client:
        login(client, settings)
        response = client.post(
            "/api/v1/pwa/demo/jobs",
            data={"text_input": "Что-то невнятное"},
            headers={"X-Requested-With": "fetch"},
        )
        final = wait_job(client, response.json()["job_id"])
        assert final["status"] == "failed"
        assert final["error_code"] == "extraction_error"
        assert "Не удалось разобрать" in final["error"]


def test_unsupported_doc_type(settings) -> None:
    with build_client(settings) as client:
        login(client, settings)
        response = client.post(
            "/api/v1/pwa/demo/jobs",
            data={"text_input": "Два стола", "doc_type": "product_card"},
            headers={"X-Requested-With": "fetch"},
        )
        assert response.status_code == 400


def test_other_tenant_job_not_visible(settings) -> None:
    with build_client(settings) as client:
        login(client, settings)
        response = client.get("/api/v1/pwa/demo/jobs/does-not-exist")
        assert response.status_code == 404


@pytest.mark.parametrize("bad_key", ["has space", "x" * 200])
def test_bad_idempotency_key_rejected(settings, bad_key: str) -> None:
    with build_client(settings) as client:
        login(client, settings)
        response = client.post(
            "/api/v1/pwa/demo/jobs",
            data={"text_input": "Два стола"},
            headers={"X-Requested-With": "fetch", "Idempotency-Key": bad_key},
        )
        assert response.status_code == 400
