"""Универсальный OpenAI-совместимый LLM-клиент извлечения (ADR-0010).

Модель возвращает только структуру. Любая арифметика остаётся в
`app/core/pricing.py`; здесь же проверяется, что `matched_sku` действительно
из переданного списка кандидатов.
"""

from __future__ import annotations

import asyncio
import json
import re
from collections.abc import Awaitable, Callable

import httpx
from pydantic import ValidationError

from app.core.errors import ExtractionError, LLMTransientError
from app.core.formatting import format_money
from app.core.models import CatalogItem, ExtractedProposalDraft

SYSTEM_PROMPT = """Ты собираешь черновик коммерческого предложения из расшифровки голосового сообщения менеджера.
Верни ТОЛЬКО JSON-объект по схеме ниже. Без markdown, без пояснений, без комментариев.

Правила:
- Извлекай только явно сказанное. Не придумывай клиентов, товары, количества и скидки.
- Позицию сопоставляй только с кандидатами из прайса; matched_sku — sku кандидата или null.
- raw_mention — фрагмент расшифровки, name — понятное название позиции.
- quantity — количество больше нуля; если количество не названо, поставь 1 и добавь предупреждение.
- override_price заполняй только если менеджер явно назвал цену, иначе null.
- Не считай суммы, скидки в деньгах и НДС — это делает другая система.
- discount_percent — скидка на позицию, global_discount_percent — общая скидка; 0 если не сказано.
- warnings — список неясностей на русском языке.

JSON Schema:
{schema}"""

REPAIR_PROMPT = (
    "Предыдущий ответ не прошёл проверку: {error}. "
    "Верни исправленный JSON-объект по схеме. Только JSON."
)


class OpenAICompatibleExtractor:
    def __init__(
        self,
        *,
        api_key: str,
        base_url: str,
        model: str,
        timeout_sec: float = 45.0,
        retries: int = 2,
        client: httpx.AsyncClient | None = None,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        backoff_base_sec: float = 1.0,
    ) -> None:
        self.model = model
        self.url = f"{base_url.rstrip('/')}/chat/completions"
        self.retries = retries
        self._sleep = sleep
        self.backoff_base_sec = backoff_base_sec
        self._client = client or httpx.AsyncClient(timeout=timeout_sec)
        self._headers = {
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
        }

    async def extract_proposal(
        self,
        transcript: str,
        candidate_items: list[CatalogItem],
        system_override: str | None = None,
    ) -> ExtractedProposalDraft:
        messages = self._build_messages(transcript, candidate_items, system_override)
        content = await self._chat(messages)

        draft, error = self._try_parse(content)
        if draft is not None:
            return self._post_validate(draft, candidate_items)

        messages.extend(
            [
                {"role": "assistant", "content": content},
                {"role": "user", "content": REPAIR_PROMPT.format(error=error)},
            ]
        )
        repaired = await self._chat(messages)
        draft, error = self._try_parse(repaired)
        if draft is not None:
            return self._post_validate(draft, candidate_items)

        raise ExtractionError(f"LLM вернул невалидный ответ после починки: {error}")

    def _build_messages(
        self,
        transcript: str,
        candidate_items: list[CatalogItem],
        system_override: str | None,
    ) -> list[dict[str, str]]:
        schema = json.dumps(
            ExtractedProposalDraft.model_json_schema(), ensure_ascii=False, indent=None
        )
        system = SYSTEM_PROMPT.format(schema=schema)
        if system_override:
            system = f"{system}\n\nДополнительные правила клиента:\n{system_override}"

        if candidate_items:
            rows = []
            for item in candidate_items:
                aliases = f" | {', '.join(item.aliases)}" if item.aliases else ""
                rows.append(
                    f"{item.sku} | {item.name} | {format_money(item.price)} | {item.unit}{aliases}"
                )
            catalog_block = "\n".join(rows)
        else:
            catalog_block = "(прайс пуст: сопоставлять позиции не с чем)"

        user = (
            f"Расшифровка:\n<<<\n{transcript}\n>>>\n\n"
            f"Кандидаты из прайса (sku | название | цена | единица | алиасы):\n{catalog_block}"
        )
        return [
            {"role": "system", "content": system},
            {"role": "user", "content": user},
        ]

    async def _chat(self, messages: list[dict[str, str]]) -> str:
        payload = {
            "model": self.model,
            "messages": messages,
            "temperature": 0,
            "response_format": {"type": "json_object"},
            "max_tokens": 2000,
        }
        attempts = self.retries + 1
        for attempt in range(attempts):
            try:
                response = await self._client.post(self.url, headers=self._headers, json=payload)
            except (httpx.TimeoutException, httpx.TransportError) as exc:
                if attempt + 1 < attempts:
                    await self._sleep(self.backoff_base_sec * (2**attempt))
                    continue
                raise LLMTransientError(f"LLM недоступна: {exc}") from exc

            if response.status_code == 200:
                return self._content(response)
            if response.status_code == 429 or 500 <= response.status_code < 600:
                if attempt + 1 < attempts:
                    await self._sleep(self.backoff_base_sec * (2**attempt))
                    continue
                raise LLMTransientError(
                    f"LLM ответила {response.status_code}: {response.text[:200]}"
                )
            raise ExtractionError(
                f"LLM ответила {response.status_code}: {response.text[:200]}"
            )

        raise LLMTransientError("LLM не ответила после повторов")

    @staticmethod
    def _content(response: httpx.Response) -> str:
        try:
            data = response.json()
            content = data["choices"][0]["message"]["content"]
        except (ValueError, KeyError, IndexError, TypeError) as exc:
            raise ExtractionError(f"Неожиданный формат ответа LLM: {response.text[:200]}") from exc
        if not isinstance(content, str) or not content.strip():
            raise ExtractionError("LLM вернула пустой ответ")
        return content

    @staticmethod
    def _try_parse(content: str) -> tuple[ExtractedProposalDraft | None, str]:
        text = _strip_code_fences(content)
        try:
            payload = json.loads(text)
        except json.JSONDecodeError as exc:
            return None, f"некорректный JSON ({exc.msg})"
        try:
            return ExtractedProposalDraft.model_validate(payload), ""
        except ValidationError as exc:
            first = exc.errors()[0]
            location = ".".join(str(part) for part in first.get("loc", ()))
            return None, f"поле {location}: {first.get('msg', 'ошибка схемы')}"

    @staticmethod
    def _post_validate(
        draft: ExtractedProposalDraft, candidates: list[CatalogItem]
    ) -> ExtractedProposalDraft:
        """Снимает выдуманные SKU и чистит предупреждения."""
        known = {item.sku for item in candidates}
        warnings = [warning.strip() for warning in draft.warnings if warning.strip()]

        for item in draft.items:
            if item.matched_sku and item.matched_sku not in known:
                warnings.append(
                    f'Модель указала несуществующий артикул «{item.matched_sku}» для «{item.name}».'
                )
                item.matched_sku = None

        deduplicated: list[str] = []
        for warning in warnings:
            if warning not in deduplicated:
                deduplicated.append(warning)

        draft.warnings = deduplicated
        return draft

    async def aclose(self) -> None:
        await self._client.aclose()


def _strip_code_fences(text: str) -> str:
    cleaned = text.strip()
    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```[a-zA-Z0-9_-]*\s*", "", cleaned)
        cleaned = re.sub(r"\s*```$", "", cleaned)
    return cleaned.strip()
