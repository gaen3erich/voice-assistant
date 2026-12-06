"""MAX API client: заголовок авторизации, upload и download (ADR-0017)."""

from __future__ import annotations

from hashlib import sha256
from pathlib import Path

import httpx
import pytest

from app.adapters.max.client import MaxApiClient
from app.config import PROJECT_ROOT
from app.core.errors import MaxApiError

CERT = PROJECT_ROOT / "deploy" / "certs" / "russian_trusted_root_ca.pem"


def test_vendored_cert_fingerprint() -> None:
    digest = sha256(CERT.read_bytes()).hexdigest()
    assert digest == "936a43fea6e8e525bcc0f81acd9c3d21b4fc4b9b68acea7906d698005afc6504"


async def test_max_client_loads_ca_bundle() -> None:
    client = MaxApiClient(
        "token",
        transport=httpx.MockTransport(lambda request: httpx.Response(200)),
        ca_bundle=CERT,
    )
    assert client._verify is not True  # noqa: SLF001 - проверяем загрузку CA
    await client.aclose()


async def test_send_message_uses_raw_authorization_header() -> None:
    captured: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured.append(request)
        return httpx.Response(200, json={"success": True})

    client = MaxApiClient(
        "secret-token",
        transport=httpx.MockTransport(handler),
        ca_bundle=None,
        retry_delay=0,
    )
    await client.send_message("42", "Привет")
    await client.aclose()

    assert captured[0].headers["authorization"] == "secret-token"
    assert captured[0].url.params["chat_id"] == "42"


async def test_send_document_uploads_and_attaches_file() -> None:
    captured: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured.append(request)
        if request.url.path == "/uploads":
            return httpx.Response(
                200, json={"url": "https://fu.oneme.ru/upload", "token": "upload-token"}
            )
        if request.url.host == "fu.oneme.ru":
            return httpx.Response(200, json={"token": "file-token"})
        return httpx.Response(200, json={"success": True})

    client = MaxApiClient(
        "token",
        transport=httpx.MockTransport(handler),
        ca_bundle=None,
        retry_delay=0,
    )
    await client.send_document("42", b"%PDF-1.4", "kp.pdf", "Готово")
    await client.aclose()

    upload = next(request for request in captured if request.url.host == "fu.oneme.ru")
    assert upload.headers["authorization"] == "token"
    message = next(request for request in captured if request.url.path == "/messages")
    assert b"file-token" in message.content


async def test_send_document_retries_attachment_not_ready() -> None:
    calls = {"messages": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/uploads":
            return httpx.Response(200, json={"url": "https://fu.oneme.ru/upload"})
        if request.url.host == "fu.oneme.ru":
            return httpx.Response(200, json={"token": "file-token"})
        calls["messages"] += 1
        if calls["messages"] == 1:
            return httpx.Response(200, json={"success": False, "code": "attachment.not.ready"})
        return httpx.Response(200, json={"success": True})

    client = MaxApiClient(
        "token",
        transport=httpx.MockTransport(handler),
        ca_bundle=None,
        retry_delay=0,
    )
    await client.send_document("42", b"%PDF-1.4", "kp.pdf", "Готово")
    await client.aclose()
    assert calls["messages"] == 2


async def test_download_audio_only_sends_token_to_trusted_hosts(tmp_path: Path) -> None:
    captured: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured.append(request)
        return httpx.Response(200, content=b"audio")

    client = MaxApiClient(
        "token",
        transport=httpx.MockTransport(handler),
        ca_bundle=None,
    )
    await client.download_audio("https://fu.oneme.ru/a.mp3", tmp_path / "a.mp3", 100)
    await client.download_audio("https://example.com/a.mp3", tmp_path / "b.mp3", 100)
    await client.aclose()

    assert captured[0].headers["authorization"] == "token"
    assert "authorization" not in captured[1].headers


async def test_download_audio_size_limit(tmp_path: Path) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=b"12345")

    client = MaxApiClient(
        "token", transport=httpx.MockTransport(handler), ca_bundle=None
    )
    with pytest.raises(MaxApiError):
        await client.download_audio("https://fu.oneme.ru/a.mp3", tmp_path / "a.mp3", 2)
    await client.aclose()


async def test_subscribe_posts_secret_and_events() -> None:
    captured: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured.append(request)
        return httpx.Response(200, json={"success": True})

    client = MaxApiClient(
        "token", transport=httpx.MockTransport(handler), ca_bundle=None
    )
    await client.subscribe("https://app.pomogatika.ru/webhooks/max/demo", "s3cret")
    await client.aclose()
    payload = __import__("json").loads(captured[0].content)
    assert payload["secret"] == "s3cret"
    assert payload["url"].endswith("/webhooks/max/demo")
