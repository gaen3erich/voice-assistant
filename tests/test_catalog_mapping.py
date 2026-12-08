"""Маппинг колонок прайса и нулевая цена (ADR-0024)."""

from __future__ import annotations

from decimal import Decimal

import pytest
from pydantic import ValidationError

from app.adapters.catalog.csv_loader import parse_catalog_csv
from app.adapters.renderer.pdf_weasy import WeasyPdfRenderer
from app.config import PROJECT_ROOT
from app.core.errors import TenantConfigError
from app.core.grounding import select_candidates
from app.core.models import ExtractedLineItem, ExtractedProposalDraft
from app.core.pricing import price_proposal
from app.core.tenants import CatalogConfig, TenantRegistry

REAL_HEADERS = "Артикул,Себес,Баркод,Краткое наименование\n"
REAL_COLUMNS = {
    "sku": "Артикул",
    "name": "Краткое наименование",
    "price": "Себес",
}


def test_maps_arbitrary_headers_and_zero_is_missing() -> None:
    text = (
        REAL_HEADERS
        + 'Z-169М150,"253,49",4673749806675,Для Свинины 500\n'
        + "Z-001M500,0,4603765479157,Аджика острая 500\n"
        + "Z-002M500,,4603765479164,Перец красный 500\n"
    )
    items = parse_catalog_csv(text, "лист", columns=REAL_COLUMNS)

    assert [item.sku for item in items] == ["Z-169М150", "Z-001M500", "Z-002M500"]
    assert items[0].name == "Для Свинины 500"
    assert items[0].price == Decimal("253.49")
    assert items[0].price_missing is False
    assert items[1].price == Decimal("0")
    assert items[1].price_missing is True
    assert items[2].price_missing is True
    assert items[0].unit == "шт"


def test_default_headers_still_work() -> None:
    items = parse_catalog_csv("sku,name,price\nST-100,Стол,1000\n", "csv")
    assert items[0].price == Decimal("1000")
    assert items[0].price_missing is False


def test_headers_with_spaces_are_matched() -> None:
    items = parse_catalog_csv(
        " sku , name , price \nST-100,Стол,1000\n",
        "csv",
    )
    assert items[0].sku == "ST-100"
    assert items[0].price == Decimal("1000")


def test_unknown_mapped_header_rejected() -> None:
    with pytest.raises(TenantConfigError) as error:
        parse_catalog_csv(REAL_HEADERS, "лист", columns=REAL_COLUMNS | {"sku": "Нет такой"})
    assert "Нет такой" in str(error.value)


def test_same_header_for_two_roles_rejected() -> None:
    with pytest.raises(TenantConfigError):
        parse_catalog_csv(
            REAL_HEADERS,
            "лист",
            columns={"sku": "Артикул", "name": "Артикул", "price": "Себес"},
        )


def test_duplicate_sku_rejected_with_mapping() -> None:
    text = (
        REAL_HEADERS
        + "A,10,,Товар\n"
        + "A,20,,Товар второй\n"
    )
    with pytest.raises(TenantConfigError) as error:
        parse_catalog_csv(text, "лист", columns=REAL_COLUMNS)
    assert "дубль sku" in str(error.value)


def test_row_with_name_and_price_but_no_sku_is_rejected() -> None:
    text = REAL_HEADERS + "ABC-1,10,,Первый товар\n" + ',"94,47",,Товар без артикула\n'

    with pytest.raises(TenantConfigError, match="строка 3: нет sku или названия"):
        parse_catalog_csv(text, "лист", columns=REAL_COLUMNS)


@pytest.mark.parametrize(
    ("sku", "expected_price", "expected_total_text"),
    [
        ("Z-169М150", Decimal("253.49"), "253,49"),
        ("Z-001M500", None, "Требует уточнения"),
    ],
)
def test_adr_catalog_example_reaches_proposal_template(
    sku: str, expected_price: Decimal | None, expected_total_text: str
) -> None:
    # Дополняем примеры ADR до размера, при котором включается отбор по артикулу.
    padding = "".join(f"ITEM-{index},100,,Позиция {index}\n" for index in range(234))
    text = (
        REAL_HEADERS
        + padding
        + 'Z-169М150,"253,49",,Для Свинины 500\n'
        + "Z-001M500,0,,Аджика острая 500\n"
    )
    items = parse_catalog_csv(text, "пример ADR-0024", columns=REAL_COLUMNS)
    candidate = select_candidates(sku, items)[0]
    assert candidate.sku == sku

    draft = ExtractedProposalDraft(
        items=[ExtractedLineItem(raw_mention=sku, matched_sku=sku, name=candidate.name, quantity=1)]
    )
    proposal = price_proposal(
        draft,
        {item.sku: item for item in items},
        proposal_number="КП-1",
        date_str="07.12.2026",
        vat_mode="none",
        vat_rate=Decimal("0"),
    )
    assert proposal.pricing_complete == (expected_price is not None)
    if expected_price is not None:
        assert proposal.grand_total == expected_price

    tenant = TenantRegistry(PROJECT_ROOT / "tenants").load("demo")
    html = WeasyPdfRenderer()._render_html(tenant, proposal)
    _, grand_row = html.split('<tr class="grand">', 1)
    total_html = grand_row.split("</tr>", 1)[0]
    assert expected_total_text in total_html
    if expected_price is None:
        assert "0,00" not in total_html


def test_tenant_config_requires_three_roles() -> None:
    with pytest.raises(ValidationError):
        CatalogConfig(columns={"sku": "Артикул", "name": "Наименование"})


def test_tenant_config_rejects_unknown_role() -> None:
    with pytest.raises(ValidationError):
        CatalogConfig(
            columns={
                "sku": "Артикул",
                "name": "Наименование",
                "price": "Цена",
                "barcode": "Баркод",
            }
        )
