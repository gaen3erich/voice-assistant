"""Прайс тенанта из CSV: локальный файл и общий парсер для Google Sheets."""

from __future__ import annotations

import asyncio
import csv
import io
import re
import threading
from decimal import Decimal, InvalidOperation
from pathlib import Path

from app.core.errors import TenantConfigError
from app.core.grounding import build_vocabulary_hint
from app.core.models import CatalogItem

REQUIRED_COLUMNS = {"sku", "name", "price"}
ALIAS_SEPARATORS = re.compile(r"[|;]")


def parse_price(raw: str) -> Decimal:
    """Принимает «1 234,50», «1234.5», «1 234.50 ₽», в том числе с `\\xa0`."""
    cleaned = raw.strip().replace("\u00a0", "").replace(" ", "")
    cleaned = cleaned.replace(",", ".")
    cleaned = re.sub(r"[^0-9.\-]", "", cleaned)
    try:
        return Decimal(cleaned)
    except InvalidOperation as exc:
        raise TenantConfigError(f"Не удалось разобрать цену: {raw!r}") from exc


def parse_catalog_csv(text: str, source_name: str = "catalog.csv") -> list[CatalogItem]:
    """Разбирает CSV-прайс из строки; общий код для файла и Google Sheets."""
    reader = csv.DictReader(io.StringIO(text.lstrip("\ufeff")))
    fieldnames = {name.strip().lower() for name in (reader.fieldnames or [])}
    missing = REQUIRED_COLUMNS - fieldnames
    if missing:
        raise TenantConfigError(
            f"В прайсе {source_name} нет колонок: {', '.join(sorted(missing))}"
        )

    items: list[CatalogItem] = []
    seen: set[str] = set()
    for line_number, row in enumerate(reader, start=2):
        normalized = {
            (key or "").strip().lower(): (value or "").strip()
            for key, value in row.items()
            if key is not None
        }
        sku = normalized.get("sku", "")
        name = normalized.get("name", "")
        if not sku and not name:
            continue
        if not sku or not name:
            raise TenantConfigError(f"Прайс {source_name}, строка {line_number}: нет sku или названия")
        if sku in seen:
            raise TenantConfigError(f"Прайс {source_name}, строка {line_number}: дубль sku {sku}")
        seen.add(sku)

        aliases = [
            alias.strip()
            for alias in ALIAS_SEPARATORS.split(normalized.get("aliases", ""))
            if alias.strip()
        ]
        try:
            price = parse_price(normalized.get("price", ""))
        except TenantConfigError as exc:
            raise TenantConfigError(
                f"Прайс {source_name}, строка {line_number}: {exc}"
            ) from exc

        items.append(
            CatalogItem(
                sku=sku,
                name=name,
                unit=normalized.get("unit") or "шт",
                price=price,
                aliases=aliases,
            )
        )

    if not items:
        raise TenantConfigError(f"Прайс {source_name} пуст")
    return items


class CsvCatalogProvider:
    """`CatalogProvider` для локального CSV; кэш сбрасывается по mtime."""

    def __init__(self, path: Path) -> None:
        self.path = Path(path)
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
        return parse_catalog_csv(text, self.path.name)
