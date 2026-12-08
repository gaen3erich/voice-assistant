"""Прайс тенанта из CSV: локальный файл и общий парсер для Google Sheets."""

from __future__ import annotations

import asyncio
import csv
import io
import re
import threading
from collections.abc import Mapping
from decimal import Decimal, InvalidOperation
from pathlib import Path

from app.core.errors import TenantConfigError
from app.core.grounding import build_vocabulary_hint
from app.core.models import CatalogItem

DEFAULT_COLUMNS = {
    "sku": "sku",
    "name": "name",
    "price": "price",
    "unit": "unit",
    "aliases": "aliases",
}
REQUIRED_ROLES = {"sku", "name", "price"}
ALIAS_SEPARATORS = re.compile(r"[|;]")


def _resolve_columns(
    columns: Mapping[str, str] | None,
    available: dict[str, str],
    source_name: str,
) -> dict[str, str]:
    requested = dict(columns if columns is not None else DEFAULT_COLUMNS)
    unknown = set(requested) - set(DEFAULT_COLUMNS)
    if unknown:
        raise TenantConfigError(
            f"В прайсе {source_name} неизвестные роли колонок: {', '.join(sorted(unknown))}"
        )
    missing_roles = REQUIRED_ROLES - set(requested)
    if missing_roles:
        raise TenantConfigError(
            f"В прайсе {source_name} не заданы роли: {', '.join(sorted(missing_roles))}"
        )

    resolved: dict[str, str] = {}
    used_headers: set[str] = set()
    for role, header in requested.items():
        actual = available.get(header.strip().casefold())
        if actual is None:
            if role in REQUIRED_ROLES or columns is not None:
                raise TenantConfigError(
                    f"В прайсе {source_name} нет колонки {header!r} для роли {role}"
                )
            continue
        key = actual.casefold()
        if key in used_headers:
            raise TenantConfigError(
                f"В прайсе {source_name} колонка {actual!r} назначена на две роли"
            )
        used_headers.add(key)
        resolved[role] = actual
    return resolved


def parse_price(raw: str) -> Decimal:
    """Принимает «1 234,50», «1234.5», «1 234.50 ₽», в том числе с `\\xa0`."""
    cleaned = raw.strip().replace("\u00a0", "").replace(" ", "")
    cleaned = cleaned.replace(",", ".")
    cleaned = re.sub(r"[^0-9.\-]", "", cleaned)
    try:
        return Decimal(cleaned)
    except InvalidOperation as exc:
        raise TenantConfigError(f"Не удалось разобрать цену: {raw!r}") from exc


def parse_catalog_csv(
    text: str,
    source_name: str = "catalog.csv",
    columns: Mapping[str, str] | None = None,
) -> list[CatalogItem]:
    """Разбирает CSV-прайс по явному маппингу колонок (ADR-0024)."""
    reader = csv.DictReader(io.StringIO(text.lstrip("\ufeff")))
    headers = [
        (name, name.strip())
        for name in (reader.fieldnames or [])
        if name is not None
    ]
    available = {stripped.casefold(): original for original, stripped in headers}
    resolved = _resolve_columns(columns, available, source_name)

    items: list[CatalogItem] = []
    seen: set[str] = set()
    for line_number, row in enumerate(reader, start=2):
        values = {
            role: (row.get(header) or "").strip()
            for role, header in resolved.items()
        }
        sku = values.get("sku", "")
        name = values.get("name", "")
        if not sku and not name:
            continue
        if not sku or not name:
            raise TenantConfigError(
                f"Прайс {source_name}, строка {line_number}: нет sku или названия"
            )
        if sku in seen:
            raise TenantConfigError(f"Прайс {source_name}, строка {line_number}: дубль sku {sku}")
        seen.add(sku)

        aliases = [
            alias.strip()
            for alias in ALIAS_SEPARATORS.split(values.get("aliases", ""))
            if alias.strip()
        ]
        raw_price = values.get("price", "")
        price_missing = not raw_price
        if price_missing:
            price = Decimal("0")
        else:
            try:
                price = parse_price(raw_price)
            except TenantConfigError as exc:
                raise TenantConfigError(
                    f"Прайс {source_name}, строка {line_number}: {exc}"
                ) from exc
            if price <= 0:
                price = Decimal("0")
                price_missing = True

        items.append(
            CatalogItem(
                sku=sku,
                name=name,
                unit=values.get("unit") or "шт",
                price=price,
                price_missing=price_missing,
                aliases=aliases,
            )
        )

    if not items:
        raise TenantConfigError(f"Прайс {source_name} пуст")
    return items


class CsvCatalogProvider:
    """`CatalogProvider` для локального CSV; кэш сбрасывается по mtime."""

    def __init__(self, path: Path, columns: Mapping[str, str] | None = None) -> None:
        self.path = Path(path)
        self.columns = dict(columns) if columns else None
        self._lock = threading.Lock()
        self._cached_mtime: float | None = None
        self._cached_items: list[CatalogItem] = []

    async def get_items(self, tenant_id: str) -> list[CatalogItem]:
        return await asyncio.to_thread(self._load)

    async def get_vocabulary_hint(self, tenant_id: str, max_chars: int = 400) -> str:
        return build_vocabulary_hint(await self.get_items(tenant_id), max_chars)

    def _load(self) -> list[CatalogItem]:
        if not self.path.is_file():
            raise TenantConfigError(f"Файл прайса не найден: {self.path}")

        mtime = self.path.stat().st_mtime
        with self._lock:
            if self._cached_mtime == mtime:
                return list(self._cached_items)
            items = self._read()
            self._cached_mtime = mtime
            self._cached_items = items
            return list(items)

    def _read(self) -> list[CatalogItem]:
        text = self.path.read_text(encoding="utf-8-sig")
        return parse_catalog_csv(text, self.path.name, columns=self.columns)
