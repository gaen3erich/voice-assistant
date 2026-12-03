"""Адаптер Nexara: multipart-поля, ошибки, ретраи, защита от галлюцинаций (ADR-0008)."""

from __future__ import annotations

import math
import struct
import wave
from pathlib import Path

import httpx
import pytest

from app.adapters.stt.nexara import NexaraSTTProvider
from app.core.errors import (
    AudioTooLongError,
    EmptyTranscriptError,
    STTAuthError,
    STTBadRequestError,
    STTQuotaError,
    STTTransientError,
)


def make_wav(path: Path, seconds: float = 0.5) -> Path:
    rate = 16000
    frames = bytearray()
    for index in range(int(seconds * rate)):
        frames += struct.pack("<h", int(4000 * math.sin(2 * math.pi * 220 * index / rate)))
    with wave.open(str(path), "wb") as writer:
        writer.setnchannels(1)
        writer.setsampwidth(2)
        writer.setframerate(rate)
        writer.writeframes(bytes(frames))
    return path


async def no_sleep(_: float) -> None:
    return None


def build_provider(handler, *, retries: int = 0) -> NexaraSTTProvider:
    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    return NexaraSTTProvider(
        api_key="secret",
        api_url="https://stt.test/v1/audio/transcriptions",
        retries=retries,
        client=client,
        sleep=no_sleep,
        backoff_base_sec=0,
    )


async def test_multipart_contract_and_success(tmp_path) -> None:
    captured: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured.append(request)
        return httpx.Response(
            200,
            json={
                "text": "Два стола",
                "duration": 0.5,
                "segments": [{"no_speech_prob": 0.0, "text": "Два стола"}],
            },
        )

    provider = build_provider(handler)
    text = await provider.transcribe(
        str(make_wav(tmp_path / "a.wav")), prompt_hint="Стол, Стул, Кресло"
    )
    assert text == "Два стола"

    request = captured[0]
    assert request.headers["authorization"] == "Bearer secret"
    body = request.content
    assert b'name="model"' in body and b"whisper-1" in body
    assert b'name="language"' in body and b"ru" in body
    assert b'name="response_format"' in body and b"verbose_json" in body
    assert b'name="file"' in body
    # prompt включает LLM-анализ, а не биас словаря, поэтому не отправляется (ADR-0008)
    assert b'name="prompt"' not in body


async def test_empty_text_is_error(tmp_path) -> None:
    provider = build_provider(lambda request: httpx.Response(200, json={"text": "   "}))
    with pytest.raises(EmptyTranscriptError):
        await provider.transcribe(str(make_wav(tmp_path / "a.wav")))


async def test_hallucination_filtered(tmp_path) -> None:
    provider = build_provider(
        lambda request: httpx.Response(200, json={"text": "Продолжение следует..."})
    )
    with pytest.raises(EmptyTranscriptError):
        await provider.transcribe(str(make_wav(tmp_path / "a.wav")))


@pytest.mark.parametrize(
    ("status", "error"),
    [
        (401, STTAuthError),
        (402, STTQuotaError),
        (413, AudioTooLongError),
        (400, STTBadRequestError),
        (422, STTBadRequestError),
    ],
)
async def test_status_mapping(tmp_path, status: int, error: type[Exception]) -> None:
    provider = build_provider(
        lambda request: httpx.Response(status, json={"detail": "причина"})
    )
    with pytest.raises(error):
        await provider.transcribe(str(make_wav(tmp_path / "a.wav")))


async def test_retry_on_429_then_success(tmp_path) -> None:
    calls = {"count": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["count"] += 1
        if calls["count"] == 1:
            return httpx.Response(429, json={"detail": "rate limit"})
        return httpx.Response(200, json={"text": "Готово"})

    provider = build_provider(handler, retries=1)
    assert await provider.transcribe(str(make_wav(tmp_path / "a.wav"))) == "Готово"
    assert calls["count"] == 2


async def test_retry_exhausted_raises_transient(tmp_path) -> None:
    provider = build_provider(
        lambda request: httpx.Response(503, json={"detail": "unavailable"}), retries=1
    )
    with pytest.raises(STTTransientError):
        await provider.transcribe(str(make_wav(tmp_path / "a.wav")))


async def test_network_error_retried(tmp_path) -> None:
    calls = {"count": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["count"] += 1
        if calls["count"] == 1:
            raise httpx.ConnectError("boom", request=request)
        return httpx.Response(200, json={"text": "Готово"})

    provider = build_provider(handler, retries=1)
    assert await provider.transcribe(str(make_wav(tmp_path / "a.wav"))) == "Готово"
    assert calls["count"] == 2


async def test_missing_file_raises(tmp_path) -> None:
    provider = build_provider(lambda request: httpx.Response(200, json={"text": "x"}))
    with pytest.raises(STTBadRequestError):
        await provider.transcribe(str(tmp_path / "nope.wav"))
