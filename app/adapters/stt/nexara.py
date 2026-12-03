"""Nexara STT-провайдер (ADR-0003, ADR-0008).

Синхронный `POST /v1/audio/transcriptions` с `response_format=verbose_json`.
Параметр `prompt` не используется: в Nexara это LLM-постобработка, а не
подсказка словаря распознавателю.
"""

from __future__ import annotations

import asyncio
import logging
import re
from collections.abc import Awaitable, Callable
from pathlib import Path

import httpx

from app.core.errors import (
    AudioTooLongError,
    EmptyTranscriptError,
    STTAuthError,
    STTBadRequestError,
    STTError,
    STTQuotaError,
    STTTransientError,
)

logger = logging.getLogger(__name__)

HALLUCINATION_PHRASES = (
    "продолжение следует",
    "субтитры сделал",
    "субтитры подготовил",
    "редактор субтитров",
    "спасибо за просмотр",
    "подпишись на канал",
    "ставьте лайки",
    "до новых встреч",
    "dimatorzok",
)

HALLUCINATION_MAX_CHARS = 60


def looks_like_hallucination(text: str) -> bool:
    """Короткий текст, совпавший с типовой фразой-галлюцинацией Whisper."""
    normalized = re.sub(r"[^\w\s]", "", text.lower()).strip()
    if not normalized or len(normalized) > HALLUCINATION_MAX_CHARS:
        return False
    return any(phrase in normalized for phrase in HALLUCINATION_PHRASES)


class NexaraSTTProvider:
    def __init__(
        self,
        *,
        api_key: str,
        api_url: str,
        model: str = "whisper-1",
        language: str = "ru",
        timeout_sec: float = 45.0,
        retries: int = 2,
        client: httpx.AsyncClient | None = None,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        backoff_base_sec: float = 1.0,
    ) -> None:
        self.api_url = api_url
        self.model = model
        self.language = language
        self.retries = retries
        self._sleep = sleep
        self.backoff_base_sec = backoff_base_sec
        self._client = client or httpx.AsyncClient(timeout=timeout_sec)
        self._headers = {"Authorization": f"Bearer {api_key}"}

    async def transcribe(
        self, audio_path: str, language: str | None = None, prompt_hint: str = ""
    ) -> str:
        # prompt_hint оставлен в контракте STTProvider (SPEC §6.2), но Nexara не
        # умеет биас распознавания: её `prompt` включает платный LLM-анализ (ADR-0008).
        if prompt_hint:
            logger.debug(
                "prompt_hint проигнорирован: Nexara не поддерживает биас словаря",
                extra={"hint_chars": len(prompt_hint)},
            )

        path = Path(audio_path)
        if not path.is_file():
            raise STTBadRequestError(f"Аудиофайл не найден: {audio_path}")

        attempts = self.retries + 1
        for attempt in range(attempts):
            try:
                response = await self._post(path, language or self.language)
            except (httpx.TimeoutException, httpx.TransportError) as exc:
                if attempt + 1 < attempts:
                    await self._sleep(self.backoff_base_sec * (2**attempt))
                    continue
                raise STTTransientError(f"Сеть недоступна: {exc}") from exc

            if response.status_code == 200:
                return self._parse(response)

            if response.status_code == 429 or 500 <= response.status_code < 600:
                if attempt + 1 < attempts:
                    await self._sleep(self.backoff_base_sec * (2**attempt))
                    continue
                raise STTTransientError(f"Nexara ответила {response.status_code}")

            self._raise_for_status(response)

        raise STTTransientError("Nexara не ответила после повторов")

    async def _post(self, path: Path, language: str) -> httpx.Response:
        data = {
            "model": self.model,
            "language": language,
            "response_format": "verbose_json",
        }
        with path.open("rb") as handle:
            return await self._client.post(
                self.api_url,
                headers=self._headers,
                files={"file": (path.name, handle, "audio/wav")},
                data=data,
            )

    @staticmethod
    def _raise_for_status(response: httpx.Response) -> None:
        code = response.status_code
        detail = _detail(response)
        if code in (401, 403):
            raise STTAuthError(f"Авторизация Nexara отклонена ({code}): {detail}")
        if code == 402:
            raise STTQuotaError(f"Нет средств на счёте Nexara: {detail}")
        if code == 413:
            raise AudioTooLongError(f"Nexara отклонила длинное аудио: {detail}")
        if code in (400, 415, 422):
            raise STTBadRequestError(f"Nexara отклонила запрос ({code}): {detail}")
        raise STTError(f"Неожиданный ответ Nexara ({code}): {detail}")

    def _parse(self, response: httpx.Response) -> str:
        try:
            payload = response.json()
        except ValueError as exc:
            raise STTError("Nexara вернула ответ не в формате JSON") from exc

        if isinstance(payload, str):
            text = payload.strip()
        else:
            text = str(payload.get("text") or "").strip()

        if not text:
            raise EmptyTranscriptError("Nexara вернула пустой транскрипт")
        if looks_like_hallucination(text):
            raise EmptyTranscriptError(f"Похоже на галлюцинацию распознавания: «{text}»")
        return text

    async def aclose(self) -> None:
        await self._client.aclose()


def _detail(response: httpx.Response) -> str:
    try:
        payload = response.json()
    except ValueError:
        return response.text[:200]
    if isinstance(payload, dict):
        detail = payload.get("detail") or payload.get("error") or payload
        return str(detail)[:200]
    return str(payload)[:200]
