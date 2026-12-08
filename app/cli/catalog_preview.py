"""Операторский предпросмотр маппинга колонок прайса (ADR-0024).

Запуск:
    python -m app.cli.catalog_preview --tenant demo
    python -m app.cli.catalog_preview --tenant demo --sku Артикул \
        --name "Краткое наименование" --price Себес
"""

from __future__ import annotations

import argparse
import csv
import io
import sys

import httpx

from app.adapters.catalog.csv_loader import DEFAULT_COLUMNS, parse_catalog_csv
from app.config import get_settings
from app.core.errors import TenantConfigError
from app.core.formatting import format_money
from app.core.tenants import TenantConfig, TenantRegistry

MAX_BYTES = 10 * 1024 * 1024


def _read_source(tenant: TenantConfig) -> str:
    if tenant.catalog.type == "csv":
        path = tenant.catalog_path()
        if not path.is_file():
            raise TenantConfigError(f"Файл прайса не найден: {path}")
        return path.read_text(encoding="utf-8-sig")

    response = httpx.get(
        tenant.catalog.source,
        follow_redirects=True,
        timeout=15,
    )
    if response.status_code != 200:
        raise TenantConfigError(f"Google Sheets вернул HTTP {response.status_code}")
    if len(response.content) > MAX_BYTES:
        raise TenantConfigError("Google Sheets: ответ больше 10 МБ")
    return response.content.decode("utf-8-sig")


def _headers(text: str) -> list[str]:
    reader = csv.reader(io.StringIO(text.lstrip("\ufeff")))
    try:
        return [cell.strip() for cell in next(reader)]
    except StopIteration as exc:
        raise TenantConfigError("Прайс пуст") from exc


def _columns_from_args(args: argparse.Namespace) -> dict[str, str] | None:
    provided = {
        role: value
        for role, value in {
            "sku": args.sku,
            "name": args.name,
            "price": args.price,
            "unit": args.unit,
            "aliases": args.aliases,
        }.items()
        if value
    }
    if not provided:
        return None
    missing = {"sku", "name", "price"} - set(provided)
    if missing:
        raise TenantConfigError(
            f"Укажите обязательные колонки: {', '.join(sorted(missing))}"
        )
    return provided


def _print_yaml(columns: dict[str, str]) -> None:
    print("\ncatalog.columns:")
    for role in ("sku", "name", "price", "unit", "aliases"):
        if role in columns:
            print(f'  {role}: "{columns[role]}"')


def run(args: argparse.Namespace) -> int:
    settings = get_settings()
    tenant = TenantRegistry(settings.tenants_dir).load(args.tenant)
    text = _read_source(tenant)
    print(f"Источник: {tenant.catalog.source}")
    print("Заголовки: " + " | ".join(_headers(text)))

    columns = _columns_from_args(args) or tenant.catalog.columns or dict(DEFAULT_COLUMNS)
    items = parse_catalog_csv(text, tenant.catalog.source, columns=columns)
    priced = sum(1 for item in items if not item.price_missing)
    missing = len(items) - priced

    print("\nПредпросмотр (Артикул | Наименование | Цена в КП):")
    for item in items[: args.limit]:
        price = "—" if item.price_missing else format_money(item.price)
        print(f"{item.sku} | {item.name} | {price}")

    print(f"\nВсего строк: {len(items)}")
    print(f"С ценой: {priced}")
    print(f"Без цены (price_missing): {missing}")
    _print_yaml(
        columns
        if args.sku or tenant.catalog.columns
        else {"sku": "sku", "name": "name", "price": "price"}
    )
    return 0


def main() -> None:
    parser = argparse.ArgumentParser(description="Предпросмотр маппинга колонок прайса")
    parser.add_argument("--tenant", required=True, help="ID тенанта")
    parser.add_argument("--sku", help="Заголовок колонки артикула")
    parser.add_argument("--name", help="Заголовок колонки названия")
    parser.add_argument("--price", help="Заголовок колонки цены")
    parser.add_argument("--unit", help="Заголовок колонки единицы измерения")
    parser.add_argument("--aliases", help="Заголовок колонки алиасов")
    parser.add_argument("--limit", type=int, default=5, help="Сколько строк показать (по умолчанию 5)")
    args = parser.parse_args()
    try:
        raise SystemExit(run(args))
    except TenantConfigError as exc:
        print(f"Ошибка: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc


if __name__ == "__main__":
    main()
