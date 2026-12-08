"""Шаблон КП: неполный расчёт не показывает окончательный итог (ADR-0023)."""

from __future__ import annotations

import re
from decimal import Decimal

from app.adapters.renderer.pdf_weasy import WeasyPdfRenderer
from app.config import PROJECT_ROOT
from app.core.models import CatalogItem, ExtractedLineItem, ExtractedProposalDraft
from app.core.pricing import price_proposal
from app.core.tenants import TenantRegistry


def make_proposal(*, missing: bool):
    draft = ExtractedProposalDraft(
        items=[
            ExtractedLineItem(
                raw_mention="лампа",
                matched_sku=None if missing else "LM-900",
                name="Лампа",
                quantity=Decimal("1"),
            )
        ]
    )
    catalog = {} if missing else {
        "LM-900": CatalogItem(sku="LM-900", name="Лампа", price=Decimal("1499.90"))
    }
    return price_proposal(
        draft,
        catalog,
        proposal_number="КП-1",
        date_str="07.12.2026",
        vat_mode="none",
        vat_rate=Decimal("0"),
    )


def grand_row(html: str) -> str:
    match = re.search(r'<tr class="grand">.*?</tr>', html, re.S)
    assert match is not None
    return match.group(0)


def test_incomplete_template_has_no_final_total() -> None:
    tenant = TenantRegistry(PROJECT_ROOT / "tenants").load("demo")
    html = WeasyPdfRenderer()._render_html(tenant, make_proposal(missing=True))
    assert "Расчёт неполный" in html
    assert "Сумма по позициям с известной ценой" in html
    row = grand_row(html)
    assert "Требует уточнения" in row
    assert "0,00" not in row


def test_complete_template_keeps_final_total() -> None:
    tenant = TenantRegistry(PROJECT_ROOT / "tenants").load("demo")
    html = WeasyPdfRenderer()._render_html(tenant, make_proposal(missing=False))
    assert "Расчёт неполный" not in html
    assert "Сумма по позициям" in html
    assert "1\u00a0499,90" in grand_row(html)
