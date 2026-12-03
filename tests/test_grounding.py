"""Нечёткий отбор кандидатов из большого прайса (SPEC §7.3)."""

from __future__ import annotations

from decimal import Decimal

from app.core.grounding import select_candidates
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
