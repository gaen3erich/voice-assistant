"""Нечёткий отбор кандидатов и словарь подсказки (SPEC §6.2, §7.3)."""

from __future__ import annotations

from decimal import Decimal

import pytest

from app.core.grounding import build_vocabulary_hint, select_candidates
from app.core.models import CatalogItem


def make_items(count: int) -> list[CatalogItem]:
    return [
        CatalogItem(sku=f"SKU-{index}", name=f"Товар номер {index}", price=Decimal("100"))
        for index in range(count)
    ]


def test_small_catalog_passed_whole() -> None:
    items = make_items(10)
    assert select_candidates("нужны стулья", items) == items


def test_large_catalog_narrowed_to_limit() -> None:
    items = make_items(300)
    items.append(CatalogItem(sku="CH-1", name="Стул офисный", price=Decimal("500")))
    selected = select_candidates("нужно два стула офисных", items, limit=30)
    assert len(selected) == 30
    assert any(item.sku == "CH-1" for item in selected[:5])


def test_aliases_used_for_matching() -> None:
    items = make_items(200)
    items.append(
        CatalogItem(sku="AL-1", name="Кресло руководителя", price=Decimal("900"), aliases=["босс"])
    )
    selected = select_candidates("нужно кресло босс", items, limit=10)
    assert selected[0].sku == "AL-1"


def test_exact_sku_included_before_fuzzy_limit() -> None:
    items = make_items(300)
    items.append(CatalogItem(sku="Z-169М150", name="Для Свинины 500", price=Decimal("253.49")))
    selected = select_candidates("нужен Z-169М150", items, limit=30)
    assert any(item.sku == "Z-169М150" for item in selected)


def test_exact_sku_normalizes_cyrillic_latin_lookalikes() -> None:
    items = make_items(300)
    items.append(CatalogItem(sku="Z-169М150", name="Для Свинины 500", price=Decimal("253.49")))
    selected = select_candidates("нужен Z-169M150", items, limit=30)
    assert any(item.sku == "Z-169М150" for item in selected)


def test_separatorless_sku_included_when_unambiguous() -> None:
    items = make_items(300)
    items.append(CatalogItem(sku="Z-169М150", name="Для Свинины 500", price=Decimal("253.49")))
    selected = select_candidates("Z169M150, 2 шт", items, limit=30)
    assert any(item.sku == "Z-169М150" for item in selected)


@pytest.mark.parametrize(
    "separator",
    ["", "-", "_", ".", "/", "\\", " ", ":", "+", ",", ";", "|", "·", "–", "—", "\u00a0"],
)
def test_sku_separator_variants_are_equivalent(separator: str) -> None:
    items = make_items(300)
    items.append(CatalogItem(sku="Z-169М150", name="Для Свинины 500", price=Decimal("253.49")))
    spoken = f"Z{separator}169{separator}M150"
    selected = select_candidates(spoken, items, limit=30)
    assert any(item.sku == "Z-169М150" for item in selected)


def test_separatorless_sku_ambiguous_is_not_guessed() -> None:
    items = make_items(300)
    items.append(CatalogItem(sku="AB-1", name="Первый", price=Decimal("100")))
    items.append(CatalogItem(sku="AB1", name="Второй", price=Decimal("200")))
    selected = select_candidates("AB1", items, limit=30)
    assert any(item.sku == "AB1" for item in selected)
    assert all(item.sku != "AB-1" for item in selected)


def test_exact_sku_does_not_match_as_substring() -> None:
    items = make_items(200)
    items.append(CatalogItem(sku="Z-1", name="Первый", price=Decimal("100")))
    selected = select_candidates("нужен Z-10", items, limit=30)
    assert all(item.sku != "Z-1" for item in selected)


def test_vocabulary_hint_dedupes_and_limits() -> None:
    items = [
        CatalogItem(sku="A", name="Стол", price=Decimal("100"), aliases=["стол", "стол письменный"]),
        CatalogItem(sku="B", name="Стул", price=Decimal("50")),
    ]
    hint = build_vocabulary_hint(items, max_chars=200)
    assert hint == "Стол, стол письменный, Стул"


def test_vocabulary_hint_respects_max_chars() -> None:
    items = make_items(50)
    hint = build_vocabulary_hint(items, max_chars=40)
    assert 0 < len(hint) <= 40
    assert not hint.endswith(",")
    assert ", " in hint


def test_vocabulary_hint_empty_catalog() -> None:
    assert build_vocabulary_hint([], max_chars=100) == ""
