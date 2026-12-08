"""Детерминированный расчёт финансов (ADR-0004).

Модель извлекает только структуру. Все цены, скидки, НДС и суммы считает этот
модуль на `Decimal` с округлением `ROUND_HALF_UP`; единственный источник цены —
прайс тенанта, кроме случая, когда менеджер явно назвал цену голосом.
"""

from __future__ import annotations

from datetime import date
from decimal import ROUND_HALF_UP, Decimal

from app.core.models import (
    CatalogItem,
    ExtractedProposalDraft,
    PricedLineItem,
    PricedProposal,
)

MONEY = Decimal("0.01")
VAT_MODES = {"none", "included", "on_top"}


def money(value: Decimal) -> Decimal:
    """Округление денежной суммы до копейки."""
    return value.quantize(MONEY, rounding=ROUND_HALF_UP)


def _line_total(unit_price: Decimal, quantity: Decimal, discount_percent: Decimal) -> Decimal:
    return money(unit_price * quantity * (Decimal("1") - discount_percent / Decimal("100")))


def make_proposal_number(day: date, suffix: str) -> str:
    """Номер КП: дата плюс короткий суффикс задачи, без сквозной нумерации в БД."""
    return f"КП-{day:%Y%m%d}-{suffix.upper()[:6]}"


def price_proposal(
    draft: ExtractedProposalDraft,
    catalog: dict[str, CatalogItem],
    *,
    proposal_number: str,
    date_str: str,
    vat_mode: str,
    vat_rate: Decimal,
    currency: str = "RUB",
    extra_warnings: list[str] | None = None,
) -> PricedProposal:
    """Подставляет цены из прайса и считает итоги.

    Позиция без совпадения в прайсе или с незаполненной/нулевой ценой не
    роняет расчёт: цена ставится 0, `price_source="missing"`, а пользователь
    получает предупреждение.
    """
    if vat_mode not in VAT_MODES:
        raise ValueError(f"Неизвестный режим НДС: {vat_mode}")

    warnings: list[str] = list(draft.warnings)
    priced_items: list[PricedLineItem] = []

    for item in draft.items:
        source = "missing"
        unit_price = Decimal("0")

        if item.override_price is not None and item.override_price >= 0:
            unit_price = item.override_price
            source = "voice_override"
        elif item.matched_sku and item.matched_sku in catalog:
            catalog_item = catalog[item.matched_sku]
            if catalog_item.price_missing or catalog_item.price <= 0:
                warnings.append(
                    f'Позиция «{item.name}»: в прайсе не заполнена цена — проверьте цену.'
                )
            else:
                unit_price = catalog_item.price
                source = "catalog"
        elif item.matched_sku:
            warnings.append(
                f'Позиция «{item.name}»: артикул «{item.matched_sku}» отсутствует '
                "в прайсе — проверьте цену."
            )
        else:
            warnings.append(f'Позиция «{item.name}» не найдена в прайсе — проверьте цену.')

        priced_items.append(
            PricedLineItem(
                sku=item.matched_sku,
                name=item.name,
                quantity=item.quantity,
                unit=item.unit,
                unit_price=unit_price,
                discount_percent=item.discount_percent,
                line_total=_line_total(unit_price, item.quantity, item.discount_percent),
                price_source=source,
            )
        )

    subtotal = money(sum((item.line_total for item in priced_items), Decimal("0")))
    discount_total = money(subtotal * draft.global_discount_percent / Decimal("100"))
    net = subtotal - discount_total

    if vat_mode == "on_top":
        vat_amount = money(net * vat_rate / Decimal("100"))
        grand_total = net + vat_amount
    elif vat_mode == "included":
        vat_amount = money(net * vat_rate / (Decimal("100") + vat_rate))
        grand_total = net
    else:
        vat_amount = Decimal("0.00")
        grand_total = net

    for warning in extra_warnings or []:
        warnings.append(warning)

    deduplicated: list[str] = []
    for warning in warnings:
        if warning not in deduplicated:
            deduplicated.append(warning)

    missing_price_count = sum(1 for item in priced_items if item.price_source == "missing")

    return PricedProposal(
        proposal_number=proposal_number,
        date_str=date_str,
        draft=draft,
        items=priced_items,
        subtotal=subtotal,
        discount_total=discount_total,
        vat_mode=vat_mode,
        vat_rate=Decimal(vat_rate),
        vat_amount=money(vat_amount),
        grand_total=money(grand_total),
        pricing_complete=missing_price_count == 0,
        missing_price_count=missing_price_count,
        currency=currency,
        warnings=deduplicated,
    )
