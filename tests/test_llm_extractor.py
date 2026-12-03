"""LLM-адаптер: JSON-режим, валидация схемы, починка ответа, защита от выдуманных SKU."""

from __future__ import annotations

import json

import httpx
import pytest

from app.adapters.llm.openai_compat import OpenAICompatibleExtractor
from app.core.errors import ExtractionError, LLMTransientError
from app.core.models import CatalogItem

CANDIDATES = [CatalogItem(sku="ST-100", name="Стол", price="1000", aliases=["стол"])]

VALID_DRAFT = {
    "client_company": "ООО Ромашка",
    "items": [
        {
            "raw_mention": "два стола",
            "matched_sku": "ST-100",
            "name": "Стол",
            "quantity": "2",
        }
    ],
    "warnings": ["Количество уточнено как 2"],
}


async def no_sleep(_: float) -> None:
    return None


def completion(content: str) -> httpx.Response:
    return httpx.Response(200, json={"choices": [{"message": {"content": content}}]})


def build(handler, *, retries: int = 0) -> OpenAICompatibleExtractor:
    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    return OpenAICompatibleExtractor(
        api_key="secret",
        base_url="https://llm.test/v1",
        model="deepseek-chat",
        retries=retries,
        client=client,
        sleep=no_sleep,
        backoff_base_sec=0,
    )


async def test_valid_json_parsed() -> None:
    captured: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured.append(request)
        return completion(json.dumps(VALID_DRAFT, ensure_ascii=False))

    draft = await build(handler).extract_proposal("Два стола", CANDIDATES)
    assert draft.client_company == "ООО Ромашка"
    assert draft.items[0].matched_sku == "ST-100"
    assert draft.items[0].quantity == 2

    payload = json.loads(captured[0].content)
    assert payload["response_format"] == {"type": "json_object"}
    assert payload["temperature"] == 0
    system = payload["messages"][0]["content"]
    assert "JSON Schema" in system
    assert "ST-100" in payload["messages"][1]["content"]


async def test_code_fences_stripped() -> None:
    handler = lambda request: completion("```json\n" + json.dumps(VALID_DRAFT, ensure_ascii=False) + "\n```")
    draft = await build(handler).extract_proposal("Два стола", CANDIDATES)
    assert draft.items[0].name == "Стол"


async def test_invented_sku_passed_through_to_pricing() -> None:
    """Адаптер не переписывает ответ модели: проверка SKU — в pricing (ADR-0004)."""
    payload = {**VALID_DRAFT, "items": [{**VALID_DRAFT["items"][0], "matched_sku": "HACK-1"}]}
    handler = lambda request: completion(json.dumps(payload, ensure_ascii=False))
    draft = await build(handler).extract_proposal("Два стола", CANDIDATES)
    assert draft.items[0].matched_sku == "HACK-1"


async def test_repair_attempt_on_invalid_json() -> None:
    calls = {"count": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["count"] += 1
        if calls["count"] == 1:
            return completion("это не json")
        return completion(json.dumps(VALID_DRAFT, ensure_ascii=False))

    draft = await build(handler).extract_proposal("Два стола", CANDIDATES)
    assert draft.items
    assert calls["count"] == 2


async def test_two_invalid_answers_raise() -> None:
    handler = lambda request: completion("не json")
    with pytest.raises(ExtractionError):
        await build(handler).extract_proposal("Два стола", CANDIDATES)


async def test_schema_violation_repaired() -> None:
    bad = {**VALID_DRAFT, "items": [{**VALID_DRAFT["items"][0], "quantity": "0"}]}
    calls = {"count": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["count"] += 1
        if calls["count"] == 1:
            return completion(json.dumps(bad, ensure_ascii=False))
        return completion(json.dumps(VALID_DRAFT, ensure_ascii=False))

    draft = await build(handler).extract_proposal("Два стола", CANDIDATES)
    assert draft.items[0].quantity == 2


async def test_server_error_transient() -> None:
    handler = lambda request: httpx.Response(503, json={"error": "unavailable"})
    with pytest.raises(LLMTransientError):
        await build(handler).extract_proposal("Два стола", CANDIDATES)


async def test_unauthorized_raises_extraction_error() -> None:
    handler = lambda request: httpx.Response(401, json={"error": "bad key"})
    with pytest.raises(ExtractionError):
        await build(handler).extract_proposal("Два стола", CANDIDATES)


async def test_empty_candidates_allowed() -> None:
    handler = lambda request: completion(json.dumps({"items": [{"raw_mention": "х", "name": "Шкаф", "quantity": 1}], "warnings": ["прайс пуст"]}))
    draft = await build(handler).extract_proposal("Шкаф", [])
    assert draft.items[0].matched_sku is None
