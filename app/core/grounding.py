"""Отбор кандидатов из прайса перед вызовом LLM (§7.3 спецификации).

Большой прайс целиком в контекст не отправляется: сначала нечёткий отбор
по названиям и алиасам, чтобы модель видела релевантное подмножество.
"""

from __future__ import annotations

from rapidfuzz import fuzz

from app.core.models import CatalogItem

FULL_CONTEXT_THRESHOLD = 150
DEFAULT_CANDIDATES = 30
DEFAULT_HINT_CHARS = 400


def build_vocabulary_hint(items: list[CatalogItem], max_chars: int = DEFAULT_HINT_CHARS) -> str:
    """Короткий словарь названий и алиасов для провайдеров, умеющих биас (SPEC §6.2)."""
    phrases: list[str] = []
    seen: set[str] = set()
    total = 0

    for item in items:
        for phrase in (item.name, *item.aliases):
            normalized = phrase.strip()
            key = normalized.lower()
            if not normalized or key in seen:
                continue
            addition = len(normalized) + (2 if phrases else 0)
            if total + addition > max_chars:
                break
            seen.add(key)
            phrases.append(normalized)
            total += addition
        if total >= max_chars:
            break

    return ", ".join(phrases)


def select_candidates(
    transcript: str,
    items: list[CatalogItem],
    *,
    limit: int = DEFAULT_CANDIDATES,
    full_context_threshold: int = FULL_CONTEXT_THRESHOLD,
) -> list[CatalogItem]:
    """Весь прайс до 150 позиций, иначе — топ по нечёткому совпадению."""
    if len(items) <= full_context_threshold:
        return list(items)

    haystack = transcript.lower()
    scored: list[tuple[float, int, CatalogItem]] = []
    for index, item in enumerate(items):
        phrases = [item.name, *item.aliases]
        score = max((fuzz.partial_ratio(phrase.lower(), haystack) for phrase in phrases if phrase), default=0.0)
        scored.append((float(score), index, item))

    scored.sort(key=lambda row: (-row[0], row[1]))
    return [item for _, _, item in scored[:limit]]
