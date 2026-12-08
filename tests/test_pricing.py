"""Расчёты финансов: скидки, режимы НДС, отсутствующий SKU, округление (ADR-0004)."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest

from app.core.models import CatalogItem, ExtractedLineItem, ExtractedProposalDraft
from app.core.pricing import make_proposal_number, money, price_proposal
from tests.conftest import make_draft

CATALOG = {
    "ST-100": CatalogItem(sku="ST-100", name="Стол", price=Decimal("1000")),
    "CH-300": CatalogItem(sku="CH-300", name="Стул", price=Decimal("500")),
}


def price(draft, *, vat_mode="none", vat_rate=Decimal("0"), extra=None):
    return price_proposal(
        draft,
        CATALOG,
        proposal_number="КП-1",
        date_str="03.12.2026",
        vat_mode=vat_mode,
        vat_rate=vat_rate,
        extra_warnings=extra,
    )


def test_line_discount_applied_per_line() -> None:
    draft = make_draft(
        items=[
            ExtractedLineItem(
                raw_mention="два стола со скидкой 10",
                matched_sku="ST-100",
                name="Стол",
                quantity=Decimal("2"),
                discount_percent=Decimal("10"),
            )
        ]
    )
    proposal = price(draft)
    assert proposal.items[0].line_total == Decimal("1800.00")
    assert proposal.subtotal == Decimal("1800.00")
    assert proposal.grand_total == Decimal("1800.00")


def test_global_discount_and_vat_on_top() -> None:
    draft = make_draft(
        global_discount_percent=Decimal("10"),
        items=[
            ExtractedLineItem(raw_mention="стол", matched_sku="ST-100", name="Стол", quantity=Decimal("1")),
            ExtractedLineItem(raw_mention="стул", matched_sku="CH-300", name="Стул", quantity=Decimal("2")),
        ],
    )
    proposal = price(draft, vat_mode="on_top", vat_rate=Decimal("20"))
    assert proposal.subtotal == Decimal("2000.00")
    assert proposal.discount_total == Decimal("200.00")
    assert proposal.vat_amount == Decimal("360.00")
    assert proposal.grand_total == Decimal("2160.00")


def test_vat_included() -> None:
    proposal = price(make_draft(), vat_mode="included", vat_rate=Decimal("20"))
    assert proposal.vat_amount == Decimal("333.33")  # 2000 * 20 / 120
    assert proposal.grand_total == Decimal("2000.00")


def test_vat_none() -> None:
    proposal = price(make_draft(), vat_mode="none")
    assert proposal.vat_amount == Decimal("0.00")
    assert proposal.grand_total == Decimal("2000.00")


def test_missing_sku_gets_warning_and_zero_price() -> None:
    draft = make_draft(
        items=[
            ExtractedLineItem(
                raw_mention="шкаф",
                matched_sku=None,
                name="Шкаф",
                quantity=Decimal("1"),
            )
        ]
    )
    proposal = price(draft)
    item = proposal.items[0]
    assert item.unit_price == Decimal("0")
    assert item.price_source == "missing"
    assert any("не найдена в прайсе" in warning for warning in proposal.warnings)


def test_unknown_matched_sku_warns_and_keeps_name() -> None:
    draft = make_draft(
        items=[
            ExtractedLineItem(
                raw_mention="стол",
                matched_sku="GHOST-1",
                name="Стол",
                quantity=Decimal("1"),
            )
        ]
    )
    proposal = price(draft)
    item = proposal.items[0]
    assert item.unit_price == Decimal("0")
    assert item.price_source == "missing"
    assert any("GHOST-1" in warning for warning in proposal.warnings)
    assert proposal.pricing_complete is False
    assert proposal.missing_price_count == 1


def test_catalog_zero_price_is_missing_and_counts() -> None:
    catalog = dict(CATALOG)
    catalog["FREE"] = CatalogItem(sku="FREE", name="Бесплатно", price=Decimal("0"))
    draft = make_draft(
        items=[
            ExtractedLineItem(
                raw_mention="бесплатно",
                matched_sku="FREE",
                name="Бесплатно",
                quantity=Decimal("1"),
            )
        ]
    )
    proposal = price_proposal(
        draft,
        catalog,
        proposal_number="КП-1",
        date_str="03.12.2026",
        vat_mode="none",
        vat_rate=Decimal("0"),
    )
    assert proposal.items[0].price_source == "missing"
    assert proposal.pricing_complete is False
    assert proposal.missing_price_count == 1


def test_voice_override_zero_is_known_and_complete() -> None:
    draft = make_draft(
        items=[
            ExtractedLineItem(
                raw_mention="бесплатно",
                matched_sku="ST-100",
                name="Стол",
                quantity=Decimal("1"),
                override_price=Decimal("0"),
            )
        ]
    )
    proposal = price(draft)
    assert proposal.items[0].price_source == "voice_override"
    assert proposal.pricing_complete is True
    assert proposal.missing_price_count == 0
    assert proposal.grand_total == Decimal("0.00")


def test_voice_override_price() -> None:
    draft = make_draft(
        items=[
            ExtractedLineItem(
                raw_mention="стол по 700",
                matched_sku="ST-100",
                name="Стол",
                quantity=Decimal("1"),
                override_price=Decimal("700"),
            )
        ]
    )
    proposal = price(draft)
    assert proposal.items[0].unit_price == Decimal("700")
    assert proposal.items[0].price_source == "voice_override"


def test_rounding_half_up() -> None:
    draft = make_draft(
        items=[
            ExtractedLineItem(
                raw_mention="три стола по 999,99",
                matched_sku="ST-100",
                name="Стол",
                quantity=Decimal("3"),
                override_price=Decimal("999.99"),
                discount_percent=Decimal("7.5"),
            )
        ]
    )
    proposal = price(draft)
    assert proposal.items[0].line_total == Decimal("2774.97")  # 2999.97 * 0.925 = 2774.97225


def test_money_quantizes() -> None:
    assert money(Decimal("10.005")) == Decimal("10.01")


def test_proposal_number_contains_date_and_suffix() -> None:
    assert make_proposal_number(date(2026, 12, 3), "abcdef123") == "КП-20261203-ABCDEF"


def test_extra_warnings_deduplicated() -> None:
    draft = ExtractedProposalDraft(items=[])
    proposal = price(draft, extra=["Проверьте адрес", "Проверьте адрес"])
    assert proposal.warnings.count("Проверьте адрес") == 1


@pytest.mark.parametrize("mode", ["bad_mode"])
def test_unknown_vat_mode_rejected(mode: str) -> None:
    with pytest.raises(ValueError):
        price(make_draft(), vat_mode=mode)
