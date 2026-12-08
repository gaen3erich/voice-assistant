"""Отбор кандидатов из прайса перед вызовом LLM (§7.3 спецификации).

Большой прайс целиком в контекст не отправляется: сначала точные SKU и
безразделительные варианты, затем нечёткий отбор по названиям и алиасам.
"""

from __future__ import annotations

import re

from rapidfuzz import fuzz

from app.core.models import CatalogItem

FULL_CONTEXT_THRESHOLD = 150
DEFAULT_CANDIDATES = 30
DEFAULT_HINT_CHARS = 400
SKU_CONFUSABLES = str.maketrans(
    {
        "а": "a",
        "в": "b",
        "е": "e",
        "з": "z",
        "к": "k",
        "м": "m",
        "н": "h",
        "о": "o",
        "р": "p",
        "с": "c",
        "т": "t",
        "у": "y",
        "х": "x",
    }
)
# Разделители внутри SKU: любой не-буквенно-цифровой символ, включая `_`.
# Это покрывает дефис, точку, слэш, пробел, двоеточие, плюс, запятую,
# типографские тире и пробелы, которые может вставить распознавание.
SKU_SEPARATOR_RE = re.compile(r"[\W_]+")
SKU_SEPARATOR_PATTERN = r"[\W_]*"


def _normalize_sku(value: str) -> str:
    """Регистр и похожие кириллические/латинские буквы для поиска артикула."""
    return value.casefold().translate(SKU_CONFUSABLES)


def _sku_key(value: str) -> str:
    """SKU без разделителей: Z-169М150, Z_169.М150 и Z 169 M 150 → z169m150."""
    return SKU_SEPARATOR_RE.sub("", _normalize_sku(value.strip()))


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


def _exact_sku_matches(transcript: str, items: list[CatalogItem]) -> list[CatalogItem]:
    """Позиции, чей артикул встречается в тексте как отдельный токен (ADR-0024)."""
    haystack = _normalize_sku(transcript)
    matches: list[CatalogItem] = []
    for item in items:
        sku = _normalize_sku(item.sku.strip())
        if not sku:
            continue
        pattern = re.compile(rf"(?<![\w-]){re.escape(sku)}(?![\w-])")
        if pattern.search(haystack):
            matches.append(item)
    return matches


def _separatorless_sku_matches(
    transcript: str,
    items: list[CatalogItem],
    *,
    exclude: set[str],
) -> list[CatalogItem]:
    """SKU без разделителей, если такое написание однозначно (ADR-0024)."""
    by_key: dict[str, list[CatalogItem]] = {}
    for item in items:
        key = _sku_key(item.sku)
        if key:
            by_key.setdefault(key, []).append(item)

    haystack = _normalize_sku(transcript)
    matches: list[CatalogItem] = []
    for key, group in by_key.items():
        if len(group) != 1 or group[0].sku in exclude:
            continue
        # Разрешаем любой разделитель (или его отсутствие) между символами SKU.
        body = SKU_SEPARATOR_PATTERN.join(re.escape(char) for char in key)
        pattern = re.compile(rf"(?<![\w]){body}(?![\w])")
        if pattern.search(haystack):
            matches.append(group[0])
    return matches


def select_candidates(
    transcript: str,
    items: list[CatalogItem],
    *,
    limit: int = DEFAULT_CANDIDATES,
    full_context_threshold: int = FULL_CONTEXT_THRESHOLD,
) -> list[CatalogItem]:
    """Весь прайс до 150 позиций, иначе — точные/бездефисные SKU плюс нечёткий топ."""
    if len(items) <= full_context_threshold:
        return list(items)

    exact = _exact_sku_matches(transcript, items)
    exact_skus = {item.sku for item in exact}
    separatorless = _separatorless_sku_matches(transcript, items, exclude=exact_skus)
    selected_sku = exact_skus | {item.sku for item in separatorless}
    scored: list[tuple[float, int, CatalogItem]] = []
    for index, item in enumerate(items):
        if item.sku in selected_sku:
            continue
        phrases = [item.name, *item.aliases]
        score = max((fuzz.partial_ratio(phrase.lower(), transcript.lower()) for phrase in phrases if phrase), default=0.0)
        scored.append((float(score), index, item))

    scored.sort(key=lambda row: (-row[0], row[1]))
    remaining = max(0, limit - len(exact) - len(separatorless))
    return (exact + separatorless + [item for _, _, item in scored[:remaining]])[:limit]
